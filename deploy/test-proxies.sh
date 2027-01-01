#!/usr/bin/env bash
# The login behind nginx and Caddy that end HTTPS, without any proxy setting in the API (ADR 0009).
#
#   deploy/test-proxies.sh        from a checkout, on a machine with docker, after building the api image
#
# The API runs as somebody new would run it: no password, no user name and no session secret, so it makes them itself.
# curl plays the browser and sends the headers one would. Everything is made up; the containers, the network and the
# work folder of the test are removed at the end. Takes about 15 seconds once the two proxy images are there.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
# A deployment under /data is a reason to stop. An unrelated data disk is common on test machines.
if [ -d /data ] && { [ ! -r /data ] || [ ! -x /data ] ||
  compgen -G '/data/*/constellation' >/dev/null || compgen -G '/data/*/starlightbox' >/dev/null; }; then
  echo "cannot rule out a Starlightbox deployment under /data; not starting" >&2
  exit 2
fi
# With fixed names the cleanup of a second run would remove the containers of the first one.
exec 9>"$HOME/.constellation-test-proxies.lock"
flock -w 300 9 || { echo "another test-proxies.sh has been running for 5 minutes; not starting" >&2; exit 75; }
image=constellation-api:${CONSTELLATION_TAG:-latest}
name=constellation-proxies
work=$(mktemp -d "$HOME/$name.XXXXXX")
failed=0
check() { if [ "$2" = "$3" ]; then echo "ok    $1: $2"; else echo "FAIL  $1: got '$2', expected '$3'"; failed=1; fi; }

cleanup() {
  docker rm -f $name-api $name-nginx $name-caddy >/dev/null 2>&1 || true
  # The data folder belongs to the container's user.
  docker run --rm --user 0 --entrypoint rm -v "$work:/work" "$image" -rf /work/data || true
  docker network rm $name >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
# The proxies read their files as another user.
chmod 755 "$work"

# --- the API, with nothing about the login or a proxy in its settings ---------------------------------------------------
mkdir -p "$work/data/snapshots" "$work/data/cells"
version=$(readlink "$repo/fixtures/snapshot-2000/current")
cp -r "$repo/fixtures/snapshot-2000/$version" "$work/data/snapshots/"
ln -s "$version" "$work/data/snapshots/current"
docker run --rm --user 0 --entrypoint chown -v "$work/data:/data" "$image" -R 10001:10001 /data
# The fixture predates account marks and there is no Immich to answer /api/users/me. Mark it as the builder would.
account=$(docker run --rm --entrypoint python -v "$work/data:/data" "$image" -c '
import json, uuid
from pathlib import Path
from constellation_core import immich
account = uuid.uuid4()
mark = {"format": immich.OWNER_FORMAT, "owner": immich.owner_mark(account)}
(Path("/data/snapshots") / immich.OWNER_FILE).write_text(json.dumps(mark))
print(account)')
docker network create $name >/dev/null
docker run -d --name $name-api --network $name --read-only --cap-drop ALL --tmpfs /tmp --tmpfs /cache:uid=10001 \
  -v "$work/data:/data" -p 127.0.0.1:22900:2290 -e STARLIGHTBOX_HOST=0.0.0.0 \
  -e STARLIGHTBOX_IMMICH_URL=http://immich.invalid -e STARLIGHTBOX_IMMICH_API_KEY=fake-key \
  -e STARLIGHTBOX_OWNER_ID="$account" -e IMMICH_PUBLIC_URL=http://immich.invalid "$image" >/dev/null

# --- the proxies ------------------------------------------------------------------------------------------------------
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=photos.example -addext subjectAltName=DNS:photos.example \
  -keyout "$work/key.pem" -out "$work/cert.pem" 2>/dev/null
chmod 644 "$work"/*.pem
cat > "$work/nginx.conf" <<NGINX
ssl_certificate /work/cert.pem;
ssl_certificate_key /work/key.pem;
# The shortest configuration there is: nginx sends its own name for the server as Host.
server { listen 8443 ssl; location / { proxy_pass http://$name-api:2290; } }
# What most guides say.
server {
  listen 8444 ssl;
  location / {
    proxy_pass http://$name-api:2290;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
  }
}
NGINX
printf 'photos.example {\n  tls internal\n  reverse_proxy %s-api:2290\n}\n' "$name" > "$work/Caddyfile"
docker run -d --name $name-nginx --network $name -v "$work/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "$work/cert.pem:/work/cert.pem:ro" -v "$work/key.pem:/work/key.pem:ro" \
  -p 127.0.0.1:22901:8443 -p 127.0.0.1:22902:8444 nginx:1.29-alpine >/dev/null
docker run -d --name $name-caddy --network $name -v "$work/Caddyfile:/etc/caddy/Caddyfile:ro" \
  -p 127.0.0.1:22903:443 caddy:2-alpine >/dev/null

# browse <port> <path> [curl options]: like a browser at https://photos.example (the port is only this test's way in)
browse() {
  local port=$1 path=$2; shift 2
  curl -sk --max-time 20 --connect-to "photos.example:443:127.0.0.1:$port" "$@" "https://photos.example$path"
}
for port in 22901 22902 22903; do
  for _ in $(seq 120); do [ "$(browse $port /healthz || true)" = ok ] && break; sleep 0.25; done
done

# --- the password it made ---------------------------------------------------------------------------------------------
log=$(docker logs $name-api 2>&1)
check "the log says where the password is" "$(grep -c 'is in the file /data/login/password' <<<"$log")" 1
in_api() { docker exec $name-api "$@"; }
password=$(in_api cat /data/login/password)
secret=$(in_api cat /data/login/session-secret)
check "the log says neither secret" "$(grep -cF -e "$password" -e "$secret" <<<"$log" || true)" 0
check "only the app can read them" "$(in_api stat -c %a /data/login /data/login/password /data/login/session-secret | xargs)" "700 600 600"

# login <port> <password> <Sec-Fetch-Site, or none sent when empty> [curl options]: status, and is the cookie Secure
login() {
  local port=$1 typed=$2 site=$3; shift 3
  browse "$port" /login -o /dev/null -D - -H "Origin: https://photos.example" ${site:+-H "Sec-Fetch-Site: $site"} \
    --data-urlencode "password=$typed" --data next=/ "$@" | tr -d '\r' |
    awk 'NR==1 {s=$2} tolower($0) ~ /^set-cookie: constellation_session/ {c = /; Secure/ ? " secure" : " plain"} END {print s c}'
}
for proxy in "22901 nginx, Host rewritten" "22902 nginx, usual headers" "22903 Caddy"; do
  port=${proxy%% *} who=${proxy#* }
  check "$who: no note about an unencrypted connection" \
    "$(browse "$port" /login -H 'Sec-Fetch-Site: none' | grep -c 'not encrypted' || true)" 0
  jar=$work/jar-$port
  check "$who: login" "$(login "$port" "$password" same-origin -c "$jar")" "303 secure"
  check "$who: the app is open" "$(browse "$port" /api/current -b "$jar" -o /dev/null -w '%{http_code}')" 200
  check "$who: a page of another site" "$(login "$port" "$password" cross-site)" 403
done
check "nginx, usual headers: a browser from before 2023" "$(login 22902 "$password" "")" "303 secure"
check "Caddy: a browser from before 2023" "$(login 22903 "$password" "")" "303 secure"
check "nginx, Host rewritten: a browser from before 2023 is refused (api.md §3.5)" "$(login 22901 "$password" "")" 403

# Straight to the API over plain HTTP, as on a home network.
check "plain HTTP: the note" "$(curl -s http://127.0.0.1:22900/login | grep -c 'not encrypted')" 1
check "plain HTTP: login" "$(curl -s -o /dev/null -D - -H 'Origin: http://127.0.0.1:22900' \
  --data-urlencode "password=$password" http://127.0.0.1:22900/login | grep -ciE '^HTTP/1.1 303|; Secure')" 1

# --- a stranger behind the same proxy -----------------------------------------------------------------------------------
for _ in 1 2 3 4 5; do login 22902 "wrong password" same-origin >/dev/null; done
check "five wrong tries: the next one waits" "$(login 22902 "$password" same-origin)" 429
check "a browser that signed in before does not" "$(login 22902 "$password" same-origin -b "$work/jar-22902")" "303 secure"

# --- a restart ----------------------------------------------------------------------------------------------------------
docker restart -t 5 $name-api >/dev/null
for _ in $(seq 120); do [ "$(browse 22903 /healthz || true)" = ok ] && break; sleep 0.25; done
check "after a restart: the same password file" "$(in_api cat /data/login/password | grep -cxF "$password")" 1
check "after a restart: the session goes on" "$(browse 22903 /api/current -b "$work/jar-22903" -o /dev/null -w '%{http_code}')" 200
in_api sh -c 'echo "another password of mine" > /data/login/password'
docker restart -t 5 $name-api >/dev/null
for _ in $(seq 120); do [ "$(browse 22903 /healthz || true)" = ok ] && break; sleep 0.25; done
check "after another password: the session is over" \
  "$(browse 22903 /api/current -b "$work/jar-22903" -o /dev/null -w '%{http_code}')" 401
check "after another password: it opens the app" "$(login 22903 "another password of mine" same-origin)" "303 secure"

if [ "$failed" = 0 ]; then echo "all checks passed"; fi
exit "$failed"
