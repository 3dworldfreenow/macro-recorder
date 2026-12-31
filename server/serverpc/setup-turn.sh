#!/bin/bash
# KeyPresser 📷 Live camera relay (TURN, coturn in Docker). Run once as root:
#   sudo bash /opt/keypresser/serverpc/setup-turn.sh
# Needed when a phone is on mobile data and can't reach your browser
# directly. Video/sound only pass through it live - nothing is stored.
set -e
[ "$(id -u)" = 0 ] || { echo "run as root: sudo bash $0"; exit 1; }
command -v docker >/dev/null || { echo "Docker is missing - run setup-server-pc.sh first"; exit 1; }
SVC_USER=keypresser
DIR=/opt/keypresser/turn
CONF_JSON=/opt/keypresser/data/turn.json
PORT=3478; MINP=49160; MAXP=49260
say() { echo; echo "=== $*"; }

say "1/4 Public IP"
IP=$(curl -fsS --max-time 8 https://api.ipify.org 2>/dev/null || true)
[[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || IP=$(hostname -I | tr ' ' '\n' | grep -vE '^(10|127|172\.(1[6-9]|2[0-9]|3[01])|192\.168)\.' | head -1)
[ -n "$IP" ] || { echo "could not find the public IP"; exit 1; }
echo "$IP"

say "2/4 Relay settings"
mkdir -p "$DIR"; chmod 700 "$DIR"
SECRET=""
[ -s "$CONF_JSON" ] && SECRET=$(python3 -c "import json;print(json.load(open('$CONF_JSON')).get('secret',''))" 2>/dev/null || true)
[ -n "$SECRET" ] || SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
cat > "$DIR/turnserver.conf" <<EOF
# made by setup-turn.sh
listening-port=$PORT
external-ip=$IP
min-port=$MINP
max-port=$MAXP
fingerprint
use-auth-secret
static-auth-secret=$SECRET
realm=keypresser
total-quota=40
user-quota=8
max-bps=4000000
stale-nonce=600
no-cli
no-tls
no-dtls
no-multicast-peers
no-software-attribute
# never relay into private networks or to this server itself
denied-peer-ip=0.0.0.0-0.255.255.255
denied-peer-ip=10.0.0.0-10.255.255.255
denied-peer-ip=100.64.0.0-100.127.255.255
denied-peer-ip=127.0.0.0-127.255.255.255
denied-peer-ip=169.254.0.0-169.254.255.255
denied-peer-ip=172.16.0.0-172.31.255.255
denied-peer-ip=192.0.0.0-192.0.0.255
denied-peer-ip=192.168.0.0-192.168.255.255
denied-peer-ip=198.18.0.0-198.19.255.255
denied-peer-ip=224.0.0.0-255.255.255.255
denied-peer-ip=::1
denied-peer-ip=$IP
simple-log
log-file=stdout
EOF
chmod 644 "$DIR/turnserver.conf"
printf '{"host": "%s", "port": %s, "secret": "%s"}\n' "$IP" "$PORT" "$SECRET" > "$CONF_JSON"
chown "$SVC_USER:" "$CONF_JSON"; chmod 600 "$CONF_JSON"

say "3/4 Firewall"
if systemctl is-active -q firewalld 2>/dev/null; then
  firewall-cmd -q --permanent --add-port=$PORT/udp --add-port=$PORT/tcp --add-port=$MINP-$MAXP/udp
  firewall-cmd -q --reload && echo "firewalld: opened $PORT and $MINP-$MAXP/udp"
else
  echo "firewalld is off - if you use another firewall, open $PORT tcp+udp and $MINP-$MAXP udp"
fi

say "4/4 Starting the relay (coturn)"
docker rm -f kp-turn >/dev/null 2>&1 || true
docker run -d --name kp-turn --restart unless-stopped --network host \
  --memory 256m --log-opt max-size=5m --log-opt max-file=2 \
  -v "$DIR/turnserver.conf:/etc/coturn/turnserver.conf:ro" \
  coturn/coturn -c /etc/coturn/turnserver.conf >/dev/null
sleep 3
docker ps --filter name=kp-turn --format '{{.Names}} {{.Status}}'
docker logs --tail 5 kp-turn 2>&1 | tail -n 5
echo
echo "✔ Relay ready on $IP:$PORT. Open a phone on the website → 📷 Camera."
