variable "proxmox_url" {
  type = string
}

variable "insecure_skip_tls_verify" {
  type    = bool
  default = false
}

variable "proxmox_username" {
  type = string
}

variable "proxmox_password" {
  type      = string
  sensitive = true
  default   = ""
}

variable "proxmox_token_secret" {
  type      = string
  sensitive = true
}

variable "proxmox_node" {
  type = string
}

variable "proxmox_pool" {
  type    = string
  default = ""
}

variable "iso_storage" {
  type = string
}

variable "vm_storage" {
  type = string
}

variable "vm_id" {
  type = number
}

variable "vm_name" {
  type = string
}

variable "os_type" {
  type    = string
  default = "l26"
}

variable "iso_file" {
  type = string
}

variable "iso_checksum" {
  type = string
}

variable "ssh_username" {
  type = string
}

variable "ssh_password" {
  type      = string
  sensitive = true
}

variable "cpu_type" {
  type    = string
  default = "x86-64-v2-AES"
}

variable "cores" {
  type    = number
  default = 2
}

variable "memory_mb" {
  type    = number
  default = 2048
}

variable "disk_gb" {
  type    = number
  default = 32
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

variable "bridge" {
  type = string
}

variable "vlan_tag" {
  type    = string
  default = ""
}

variable "http_interface" {
  type    = string
  default = ""
}

variable "answer_dir" {
  type = string
}


variable "skip_convert_to_template" {
  type    = bool
  default = true
}
