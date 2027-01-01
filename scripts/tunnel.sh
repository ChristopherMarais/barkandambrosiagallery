#!/usr/bin/env bash
# Visitors reach the site through a Cloudflare Tunnel: this server calls Cloudflare and keeps the line open, so no port of it has to be
# open for them. docs/cloudflare_tunnel.md says what to do in which order. Run on the server, for staging first and later for the live site:
#
#   sudo bash scripts/tunnel.sh staging setup    # make the tunnel and start it. Nothing changes for visitors
#   sudo bash scripts/tunnel.sh staging switch   # from now on visitors of this site come through the tunnel
#   sudo bash scripts/tunnel.sh staging status   # is it connected, and do visitors come through it?
#   sudo bash scripts/tunnel.sh staging stop     # take it away. First bring the address back (docs/cloudflare_tunnel.md)
#   sudo bash scripts/tunnel.sh live setup       # ... and so on
#
# `setup` may run again at any time: it starts the version that docker-compose.tunnel.yml names.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=/opt/barkandambrosia_tunnel   # not in barkandambrosia_data: that folder goes to Dropbox every week
DOMAIN=barkandambrosiagallery.org

case "${1:-}" in
  live)    PROJECT=barkandambrosiagallery; ADDRESSES=("$DOMAIN" "www.$DOMAIN") ;;
  staging) PROJECT=barkandambrosia-staging; ADDRESSES=("staging.$DOMAIN") ;;
  *) sed -n '2,11p' "$0"; exit 2 ;;
esac
WHICH="$1"
DO="${2:-status}"
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash scripts/tunnel.sh $WHICH $DO"; exit 1; }
SITE="https://${ADDRESSES[0]}"
NAME="barkandambrosia-tunnel-$WHICH"   # of the tunnel at Cloudflare, and of the Compose project here
LINE="$NAME-cloudflared-1"
FOLDER="$ROOT/$WHICH"                  # holds credentials.json: whoever has it can answer in the site's name
IMAGE="$(sed -n 's/^ *image: *//p' docker-compose.tunnel.yml)"

cloudflare() { docker run --rm -v "$FOLDER:/home/nonroot/.cloudflared" "$IMAGE" tunnel "$@"; }
tunnel_id() { sed -n 's/.*"TunnelID" *: *"\([0-9a-f-]*\)".*/\1/p' "$FOLDER/credentials.json"; }
compose() {
  TUNNEL_ID="$(tunnel_id)" TUNNEL_FOLDER="$FOLDER" SITE_NETWORK="${PROJECT}_default" \
    docker compose -f docker-compose.tunnel.yml -p "$NAME" "$@"
}
connected() { [ "$(docker inspect -f '{{.State.Health.Status}}' "$LINE" 2>/dev/null)" = healthy ]; }
came_through() {   # how many requests, since the tunnel was started
  local ip; ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$LINE")"
  curl -fsS --max-time 5 "http://$ip:2000/metrics" | awk '/^cloudflared_tunnel_total_requests/ { n = $2 } END { printf "%d\n", n }'
}
answers() {        # answers <address>. Staging sends everybody to its sign-in page
  case "$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://$1/")" in 200|302) ;; *) return 1 ;; esac
}
all_answer() { local address; for address in "${ADDRESSES[@]}"; do answers "$address" || return 1; done; }
takes_forms() {    # does the site read the sign-in form, or refuse it because it seems to come from another address?
  local jar word code; jar="$(mktemp)"
  word="$(curl -s --max-time 15 -c "$jar" "$SITE/accounts/login/" | sed -n 's/.*name="csrfmiddlewaretoken" value="\([^"]*\)".*/\1/p' | head -1)"
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -b "$jar" -H "Origin: $SITE" -H "Referer: $SITE/accounts/login/" \
    -d "csrfmiddlewaretoken=$word" -d 'username=nobody at all' -d 'password=-' "$SITE/accounts/login/")"
  rm -f "$jar"
  [ "$code" = 200 ]   # the page again: no such name
}
sign_in() {        # to Cloudflare, in your browser. It leaves cert.pem here, with which a tunnel can be made and an address moved
  [ ! -s "$FOLDER/cert.pem" ] || return 0
  echo "Open the link below in your browser, sign in to Cloudflare, choose $DOMAIN and click Authorize."
  cloudflare login
}
way_back() {
  local ip; ip="$(hostname -I 2>/dev/null | awk '{ print $1 }')" || true
  echo "The way back: at Cloudflare, DNS, Records, edit ${ADDRESSES[*]}: type A, content ${ip:-the IP address of this server}, proxy on."
  if [ "$WHICH" = staging ]; then echo "Then turn its rule at Rules, Origin Rules (port 8080) on again."; fi
}

case "$DO" in
  setup)
    docker network inspect "${PROJECT}_default" >/dev/null 2>&1 || { echo "The $WHICH site does not run here: nothing done."; exit 1; }
    if [ ! -s "$FOLDER/credentials.json" ]; then
      mkdir -p "$FOLDER"
      chmod 700 "$FOLDER"
      chown 65532:65532 "$FOLDER"   # the user that cloudflared runs as
      sign_in
      cloudflare create --credentials-file /home/nonroot/.cloudflared/credentials.json "$NAME"
    fi
    compose up -d --wait --wait-timeout 90 || { docker logs --tail 15 "$LINE"; echo "The tunnel has no connection to Cloudflare. Nothing changed for visitors."; exit 1; }
    echo "The tunnel is connected. Nothing changed for visitors yet: sudo bash scripts/tunnel.sh $WHICH switch" ;;
  switch)
    connected || { echo "The tunnel is not connected: sudo bash scripts/tunnel.sh $WHICH setup"; exit 1; }
    docker exec "$PROJECT-web-1" test -f /app/beetlesgallery/beetles_app/cloudflare.py || {
      echo "The $WHICH site is a version from before the tunnel, and could refuse every form. Update it first."; exit 1; }
    all_answer || { echo "$SITE does not answer now. Repair that first: nothing done."; exit 1; }
    FORMS=unknown   # Cloudflare may refuse a form that no browser sent
    if takes_forms; then FORMS=yes; fi
    way_back
    read -r -p "Send the visitors of ${ADDRESSES[*]} through the tunnel now? [y/N] " reply
    [[ "$reply" =~ ^[Yy] ]] || { echo "Nothing done."; exit 1; }
    sign_in
    BEFORE="$(came_through)"
    for address in "${ADDRESSES[@]}"; do cloudflare route dns --overwrite-dns "$(tunnel_id)" "$address"; done
    rm -f "$FOLDER/cert.pem"   # it may change the domain's addresses. The tunnel runs without it
    if [ "$WHICH" = staging ]; then echo "Now turn off its rule at Cloudflare: Rules, Origin Rules (port 8080). The tunnel needs no port."; fi
    UNTIL=$((SECONDS + ${TUNNEL_WAIT:-180}))
    until all_answer && [ "$(came_through)" -gt "$BEFORE" ]; do
      if [ "$SECONDS" -ge "$UNTIL" ]; then
        echo "$SITE still does not answer through the tunnel (docs/cloudflare_tunnel.md, \"When something is wrong\")."
        way_back
        exit 1
      fi
      sleep 5
    done
    if [ "$FORMS" = yes ] && ! takes_forms; then
      echo "$SITE answers through the tunnel, but it refuses forms, so nobody can sign in."
      way_back
      exit 1
    fi
    echo "$SITE answers through the tunnel. Sign in once in your browser to see that this works too." ;;
  status)
    if connected; then echo "The tunnel is connected."; else echo "The tunnel is NOT connected: docker logs --tail 30 $LINE"; fi
    if docker inspect "$LINE" >/dev/null 2>&1; then
      echo "Requests that came through it since $(docker inspect -f '{{.State.StartedAt}}' "$LINE" | cut -c1-16 | tr T ' ') UTC: $(came_through)"
    fi
    for address in "${ADDRESSES[@]}"; do
      if answers "$address"; then echo "https://$address answers."; else echo "https://$address does NOT answer."; fi
    done
    MADE="${IMAGE#*:}"   # 2026.12.2@sha256:...
    AGE=$(( ($(date +%Y) - ${MADE%%.*}) * 12 + 10#$(date +%m) - $(cut -d. -f2 <<<"$MADE") ))
    if [ "$AGE" -ge 10 ]; then echo "Its version is $AGE months old. Cloudflare keeps one working for a year: put a newer one into docker-compose.tunnel.yml."; fi ;;
  stop)
    read -r -p "Do ${ADDRESSES[*]} lead to this server again, without the tunnel? Otherwise nobody can open them. [y/N] " reply
    [[ "$reply" =~ ^[Yy] ]] || { echo "Nothing done."; exit 1; }
    compose down
    echo "Stopped. $FOLDER stays: setup starts the same tunnel again." ;;
  *) sed -n '2,11p' "$0"; exit 2 ;;
esac
