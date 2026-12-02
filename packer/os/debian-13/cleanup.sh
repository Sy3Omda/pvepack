#!/bin/sh
# pvepack Linux cleanup: strip build identity and state from the template.
set -eu
sudo -n true

# Clones get a fresh instance: cloud-init state, machine-id and SSH host keys.
sudo cloud-init clean --logs --seed 2>/dev/null || sudo cloud-init clean --logs 2>/dev/null || true
sudo truncate -s 0 /etc/machine-id 2>/dev/null || true
sudo rm -f /var/lib/dbus/machine-id 2>/dev/null || true
sudo rm -f /etc/ssh/ssh_host_* 2>/dev/null || true

# Build logs and caches (the installer log can contain the preseed content).
sudo rm -rf /var/log/installer /var/lib/apt/lists/* /var/cache/apt/archives/* 2>/dev/null || true
sudo rm -f /root/.bash_history /var/log/apt/history.log* /var/log/apt/term.log* 2>/dev/null || true
sudo journalctl --rotate >/dev/null 2>&1 || true
sudo journalctl --vacuum-time=1s >/dev/null 2>&1 || true
sync
echo "pvepack cleanup: done"
