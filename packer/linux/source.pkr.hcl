/*
 * pvepack Linux source.  The installer is driven by preseed/autoinstall
 * fetched from Packer's HTTP server; the build user created by the installer
 * is used for SSH provisioners, then removed and the guest powered off.
 */
locals {
  # Drive GRUB from its command line (the ISO menu advertises `c`): the menu
  # editor cursor position is not stable across images, while explicit
  # linux/initrd/boot lines are deterministic.
  debian_boot = [
    "c<wait>",
    "linux /install.amd/vmlinuz auto=true priority=critical preseed/url=http://{{ .HTTPIP }}:{{ .HTTPPort }}/preseed.cfg --- quiet<enter><wait>",
    "initrd /install.amd/initrd.gz<enter><wait>",
    "boot<enter><wait>",
  ]
}

source "proxmox-iso" "linux" {
  proxmox_url              = var.proxmox_url
  insecure_skip_tls_verify = var.insecure_skip_tls_verify
  username                 = var.proxmox_username
  password                 = var.proxmox_password
  token                    = var.proxmox_token_secret
  node                     = var.proxmox_node
  pool                     = var.proxmox_pool

  vm_id                    = var.vm_id
  vm_name                  = var.vm_name
  os                       = var.os_type
  machine                  = var.machine
  bios                     = var.bios
  cpu_type                 = var.cpu_type
  cores                    = var.cores
  memory                   = var.memory_mb
  scsi_controller          = "virtio-scsi-single"
  skip_convert_to_template = var.skip_convert_to_template
  qemu_agent               = true

  boot         = "order=scsi0;ide2;net0"
  boot_wait    = "16s"
  boot_command = local.debian_boot

  # The rendered answer directory is served to the installer and is also the
  # source of the SSH finish/cleanup scripts.
  http_directory = var.answer_dir
  http_interface = var.http_interface

  disks {
    type         = "scsi"
    storage_pool = var.vm_storage
    disk_size    = "${var.disk_gb}G"
    io_thread    = true
    discard      = true
  }

  network_adapters {
    model    = "e1000"
    bridge   = var.bridge
    vlan_tag = var.vlan_tag
  }

  dynamic "efi_config" {
    for_each = var.efi ? [1] : []
    content {
      efi_storage_pool  = var.vm_storage
      efi_format        = "raw"
      efi_type          = "4m"
      pre_enrolled_keys = var.secure_boot
    }
  }

  boot_iso {
    iso_file         = var.iso_file
    iso_checksum     = var.iso_checksum
    iso_storage_pool = var.iso_storage
  }

  communicator      = "ssh"
  ssh_username      = var.ssh_username
  ssh_password      = var.ssh_password
  ssh_timeout       = "60m"
  ssh_pty           = true
  ssh_handshake_attempts = 60
}
