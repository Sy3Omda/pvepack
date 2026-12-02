/*
 * pvepack Windows source. Answer files and the virtio-win ISO are attached as
 * extra IDE devices; the answer CD is labelled OEMDRV and staged by the
 * Autounattend specialize command. WinRM is HTTPS 5986 with the build password.
 */
source "proxmox-iso" "windows" {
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
  # Boot the Windows ISO (ide2) first; Packer's default order omitted it.
  # Disk first, CD fallback: the empty disk falls through to the ISO on first
  # boot, and after the install reboot the disk boots Setup instead of
  # restarting the installer from the CD ("computer restarted unexpectedly").
  boot = "order=scsi0;ide2;net0"
  # Windows media waits at "Press any key to boot from CD"; send keys.
  boot_key_interval = "1s"
  boot_wait         = "5s"
  # The "Press any key to boot from CD or DVD" prompt window is not fixed; type
  # over a wide span so a slow OVMF/ISO boot cannot miss it (a missed prompt
  # skips the CD and leaves the VM at an empty-disk PXE loop with no writes).
  boot_command = ["<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>", "<spacebar>"]

  cloud_init                          = var.cloud_init && !var.skip_convert_to_template
  cloud_init_storage_pool             = var.vm_storage
  cloud_init_disable_upgrade_packages = true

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

  dynamic "tpm_config" {
    for_each = var.tpm_enabled ? [1] : []
    content {
      tpm_storage_pool = var.vm_storage
      tpm_version      = var.tpm_version
    }
  }

  boot_iso {
    iso_file         = var.iso_file
    iso_checksum     = var.iso_checksum
    iso_storage_pool = var.iso_storage
  }

  # The boot ISO is pinned to ide2 (Packer's plugin default when `type`/`index`
  # are omitted). The two additional_iso_files below are auto-assigned the next
  # free IDE slots in definition order (virtio-win to ide0, then the answer CD
  # to ide1), so guest drive letters are not fixed and must not be assumed. The
  # windowsPE DriverPaths deliberately probe D:/E:/F: for every injected driver,
  # so the install does not depend on which CD Windows enumerates as which letter.
  additional_iso_files {
    type             = "ide"
    unmount          = false
    iso_file         = var.virtio_iso_file
    iso_checksum     = var.virtio_iso_checksum
    iso_storage_pool = var.iso_storage
  }

  additional_iso_files {
    type             = "ide"
    unmount          = false
    cd_label         = "OEMDRV"
    iso_storage_pool = var.iso_storage
    cd_files         = var.answer_files
  }

  communicator   = "winrm"
  winrm_username = var.winrm_username
  winrm_password = var.winrm_password
  winrm_host     = var.winrm_host != "" ? var.winrm_host : null
  winrm_port     = 5986
  winrm_use_ssl  = true
  winrm_insecure = true
  winrm_use_ntlm = false
  winrm_timeout  = "120m"
  task_timeout   = "30m"
}
