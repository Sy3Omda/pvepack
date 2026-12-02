variable "proxmox_url" { type = string }
variable "proxmox_username" { type = string }
variable "proxmox_password" {
  type      = string
  sensitive = true
  default   = ""
}
variable "proxmox_token_secret" {
  type      = string
  sensitive = true
}
variable "proxmox_node" { type = string }
variable "proxmox_pool" {
  type    = string
  default = ""
}
variable "iso_storage" { type = string }
variable "vm_storage" { type = string }
variable "vm_id" { type = number }
variable "vm_name" { type = string }
variable "os_type" {
  type    = string
  default = "win11"
}
variable "iso_file" { type = string }
variable "iso_checksum" { type = string }
variable "winrm_password" {
  type      = string
  sensitive = true
}
variable "winrm_username" { type = string }
variable "winrm_host" {
  type    = string
  default = ""
}
variable "build_network_mode" {
  type    = string
  default = "dhcp"
}
variable "cpu_type" {
  type    = string
  default = "x86-64-v2-AES"
}
variable "machine" {
  type    = string
  default = "q35"
}
variable "bios" {
  type    = string
  default = "ovmf"
}
variable "efi" {
  type    = bool
  default = true
}
variable "secure_boot" {
  type    = bool
  default = false
}
variable "tpm_enabled" {
  type    = bool
  default = false
}
variable "tpm_version" {
  type    = string
  default = "v2.0"
}
variable "os_dir" {
  type    = string
  default = "os/windows-11-ltsc2024"
}
variable "build_mode" {
  type    = string
  default = "customized"
}
variable "update_passes" {
  type    = number
  default = 0
}
variable "answer_files" {
  type    = list(string)
  default = []
}
variable "cores" {
  type    = number
  default = 2
}
variable "memory_mb" {
  type    = number
  default = 6144
}
variable "disk_gb" {
  type    = number
  default = 64
}
variable "bridge" {
  type    = string
  default = "vmbr0"
}
variable "vlan_tag" {
  type    = string
  default = ""
}
variable "virtio_iso_file" {
  type = string
}
variable "virtio_iso_checksum" {
  type = string
}
variable "skip_convert_to_template" {
  type    = bool
  default = false
}
variable "cloud_init" {
  type    = bool
  default = true
}
variable "profile" {
  type    = string
  default = "standard"
}
variable "insecure_skip_tls_verify" {
  type    = bool
  default = false
}
