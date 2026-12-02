# Validate-only values. Not a real build configuration and contains no secrets.
proxmox_url              = "https://127.0.0.1:8006/api2/json"
proxmox_username         = "pvepack@pve!build"
proxmox_password         = ""
proxmox_token_secret     = "validate-only"
proxmox_node             = "pve"
vm_id                    = 999999
vm_name                  = "packer-validate-only"
iso_storage              = "local"
vm_storage               = "local-lvm"
iso_file                 = "local:iso/validate-only.iso"
iso_checksum             = "sha256:0000000000000000000000000000000000000000000000000000000000000000"
winrm_password           = "validate-only"
winrm_username           = "pvepack-validate"
winrm_host               = ""
build_network_mode       = "dhcp"
vlan_tag                 = ""
virtio_iso_file          = "local:iso/virtio-win-validate.iso"
virtio_iso_checksum      = "none"
# Validate the real answer files (placeholders are only rendered at build
# time, so Packer only has to see that the paths exist).
answer_files             = [
  "os/windows-11-ltsc2024/Autounattend.xml",
  "os/windows-11-ltsc2024/bootstrap-specialize.cmd",
  "os/windows-11-ltsc2024/sysprep-unattend.xml",
  "os/windows-11-ltsc2024/bootstrap-system.ps1",
  "os/windows-11-ltsc2024/bootstrap-firstlogon.ps1",
  "os/windows-11-ltsc2024/cloudbase-init.conf",
  "os/windows-11-ltsc2024/cloudbase-init-unattend.conf",
]
skip_convert_to_template = true
cloud_init               = false
insecure_skip_tls_verify = true
profile                  = "standard"
update_passes           = 4
