#!/bin/sh
# pvepack Linux shutdown: remove the build account, then power the VM off.
# The shutdown runs from the root shell spawned before the account disappears,
# so Packer's SSH channel dies inside this provisioner (expected: pvepack
# recovers the stopped VM and converts it to the template).
set -eu

echo 'pvepack shutdown: removing the build account and powering off; the SSH disconnect is expected.'
sudo -n sh -c '
  rm -f /etc/sudoers.d/pvepack-build
  userdel -r -f "{{BUILD_USER}}" 2>/dev/null || userdel -f "{{BUILD_USER}}" 2>/dev/null || true
  rm -rf "/home/{{BUILD_USER}}" 2>/dev/null || true
  sync
  shutdown -h now
'
