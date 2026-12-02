#!/bin/sh
# pvepack Linux finish: services and cloud-init datasource configuration.
set -eu
sudo -n true

for service in qemu-guest-agent cloud-init ssh; do
  sudo systemctl enable "$service" >/dev/null 2>&1 || true
done

# Proxmox serves clone metadata on a NoCloud (cidata) or ConfigDrive volume.
sudo install -d -m 0755 /etc/cloud/cloud.cfg.d
printf '%s\n' 'datasource_list: [NoCloud, ConfigDrive]' \
  | sudo tee /etc/cloud/cloud.cfg.d/99-pvepack.cfg >/dev/null

# cloud-init owns the network: drop the installer's DHCP stanza so a clone's
# Cloud-Init network settings take effect.
printf 'auto lo\niface lo inet loopback\n' | sudo tee /etc/network/interfaces >/dev/null
sudo rm -f /etc/network/interfaces.d/* 2>/dev/null || true

echo "pvepack finish: done"
