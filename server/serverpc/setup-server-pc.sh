#!/bin/bash
# KeyPresser ☁ Server PC - one-time setup. Run as root:
#   sudo bash /opt/keypresser/serverpc/setup-server-pc.sh
# Installs Docker (CentOS 7 / Rocky / Alma / Ubuntu / Debian), adds 4 GB swap,
# installs the kp-serverpc helper and lets the server run ONLY that with sudo,
# then builds the browser box. Safe to run again (after updates, too).
set -e
[ "$(id -u)" = 0 ] || { echo "run as root: sudo bash $0"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
SVC_USER=keypresser
id "$SVC_USER" >/dev/null 2>&1 || { echo "no user $SVC_USER"; exit 1; }
say() { echo; echo "=== $*"; }

# Chrome box needs room: stop if the disk is almost full
FREE_GB=$(df -P -BG / | awk 'NR==2{gsub("G","",$4); print $4}')
if [ "${FREE_GB:-0}" -lt 6 ]; then
  echo "✖ Only ${FREE_GB} GB free on the disk - need at least 6 GB. Free some space first:"
  echo "   docker builder prune -af ; docker image prune -f ; df -h /"
  exit 1
fi

say "1/5 Docker"
if ! command -v docker >/dev/null; then
  if [ -f /etc/centos-release ] && grep -q ' 7\.' /etc/centos-release; then
    # CentOS 7 is end-of-life: its mirrors moved to vault.centos.org
    if ! yum -q makecache >/dev/null 2>&1; then
      sed -i -e 's/^mirrorlist=/#mirrorlist=/' \
             -e 's|^#\?baseurl=http://mirror.centos.org|baseurl=http://vault.centos.org|' \
             /etc/yum.repos.d/CentOS-*.repo
      yum clean all -q
    fi
  fi
  if command -v yum >/dev/null; then
    yum install -y -q yum-utils device-mapper-persistent-data lvm2
    yum-config-manager -q --add-repo https://download.docker.com/linux/centos/docker-ce.repo
    yum install -y -q docker-ce docker-ce-cli containerd.io
  else
    apt-get update -q && apt-get install -y -q docker.io
  fi
fi
systemctl enable --now docker
docker version --format 'Docker {{.Server.Version}}'

say "2/5 Swap (2 GB, so Chrome can't run the server out of memory)"
if [ "$(swapon --show=NAME --noheadings | wc -l)" = 0 ] && [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -q vm.swappiness=10
  echo 'vm.swappiness=10' > /etc/sysctl.d/90-kp-swap.conf
fi
free -h | sed -n '1,3p'

say "3/5 Helper + permission"
install -o root -g root -m 0755 "$HERE/kp-serverpc" /usr/local/sbin/kp-serverpc
echo "$SVC_USER ALL=(root) NOPASSWD: /usr/local/sbin/kp-serverpc" > /etc/sudoers.d/kp-serverpc
chmod 0440 /etc/sudoers.d/kp-serverpc
visudo -cf /etc/sudoers.d/kp-serverpc
# the service must be allowed to use sudo for that one helper
UNIT=$(systemctl show -p FragmentPath keypresser 2>/dev/null | cut -d= -f2)
if [ -n "$UNIT" ] && grep -q '^NoNewPrivileges=\(yes\|true\)' "$UNIT"; then
  mkdir -p /etc/systemd/system/keypresser.service.d
  printf '[Service]\nNoNewPrivileges=false\n' > /etc/systemd/system/keypresser.service.d/serverpc.conf
  systemctl daemon-reload
fi

say "4/5 Folders"
mkdir -p /opt/keypresser/data/serverpc
chown "$SVC_USER:" /opt/keypresser/data/serverpc
chmod 700 /opt/keypresser/data/serverpc

say "4b Live browser through Apache (only for people logged in to the website)"
SEC_FILE=/opt/keypresser/data/serverpc/vnc_secret
[ -s "$SEC_FILE" ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$SEC_FILE"
chown "$SVC_USER:" "$SEC_FILE"; chmod 600 "$SEC_FILE"
SEC=$(cat "$SEC_FILE")
if [ -d /etc/httpd/conf.d ]; then
  INC=/etc/httpd/conf.d/kp-vnc.inc
  cat > "$INC" <<EOF2
# KeyPresser ☁ Server PC live browser (made by setup-server-pc.sh)
ProxyPass /kpvnc/ !
RewriteEngine On
RewriteCond %{HTTP_COOKIE} !(^|;\s*)kpvnc=$SEC(;|\$)
RewriteRule ^/kpvnc/ - [F,L]
RewriteCond %{HTTP:Upgrade} websocket [NC]
RewriteRule ^/kpvnc/(61[0-9][0-9])/(.*)\$ ws://127.0.0.1:\$1/\$2 [P,L]
RewriteRule ^/kpvnc/(61[0-9][0-9])/(.*)\$ http://127.0.0.1:\$1/\$2 [P,L]
EOF2
  chmod 600 "$INC"
  httpd -M 2>/dev/null | grep -q proxy_wstunnel || \
    echo "LoadModule proxy_wstunnel_module modules/mod_proxy_wstunnel.so" > /etc/httpd/conf.modules.d/01-kp-wstunnel.conf
  for f in $(grep -l '127.0.0.1:5055' /etc/httpd/conf.d/*.conf 2>/dev/null); do
    grep -q 'kp-vnc.inc' "$f" && continue
    cp -p "$f" "$f.kpbak"
    # put the include before the first "ProxyPass / ..." line of each site
    awk -v inc="    Include $INC" '!done && /^[[:space:]]*ProxyPass[[:space:]]+\/[[:space:]]/ {print inc; done=1} {print}' "$f.kpbak" > "$f"
    echo "added live browser to $f"
  done
  if apachectl configtest 2>&1 | grep -q 'Syntax OK'; then
    systemctl reload httpd && echo "Apache reloaded"
    rm -f /etc/httpd/conf.d/*.conf.kpbak
    grep -lq 'kp-vnc.inc' /etc/httpd/conf.d/*.conf || \
      echo "NOTE: no 'ProxyPass / http://127.0.0.1:5055/' line found - send the site's Apache file to get the live browser added"
  else
    echo "Apache config test failed - putting the old files back:"
    apachectl configtest 2>&1 | tail -n 5
    for f in /etc/httpd/conf.d/*.conf.kpbak; do [ -f "$f" ] && mv -f "$f" "${f%.kpbak}"; done
  fi
else
  echo "No Apache (httpd) found - add the /kpvnc/ proxy by hand."
fi

say "5/5 Building the browser box (Ubuntu + Chrome, first time 5-10 min)"
/usr/local/sbin/kp-serverpc build
# start the server PCs again with the new box (and live browser port)
for d in /opt/keypresser/data/serverpc/*/; do
  n=$(basename "$d"); [ -f "$d/kp.env" ] || continue
  grep -q '^KP_VNC_PORT=61' "$d/kp.env" || continue
  /usr/local/sbin/kp-serverpc start "$n" || true
done

echo
systemctl restart keypresser 2>/dev/null || true
echo "✔ Done. Open the website → ☁ Server PC → ➕ Add."
