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

say "2/5 Swap (4 GB, so Chrome can't run the server out of memory)"
if [ "$(swapon --show=NAME --noheadings | wc -l)" = 0 ] && [ ! -f /swapfile ]; then
  fallocate -l 4G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=4096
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

say "5/5 Building the browser box (Ubuntu + Chrome, first time 5-10 min)"
/usr/local/sbin/kp-serverpc build

echo
systemctl restart keypresser 2>/dev/null || true
echo "✔ Done. Open the website → ☁ Server PC → ➕ Add."
