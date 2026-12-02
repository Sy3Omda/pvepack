locals {
  customized = var.build_mode == "customized"
  upd1       = local.customized && var.update_passes >= 1
  upd2       = local.customized && var.update_passes >= 2
  upd3       = local.customized && var.update_passes >= 3
  upd4       = local.customized && var.update_passes >= 4
}

build {
  sources = ["source.proxmox-iso.windows"]

  # The pinned Cloudbase MSI is staged from the answer ISO by specialize. This
  # avoids Packer's very slow WinRM file-transfer protocol for a 50+ MB MSI.
  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.customized ? [1] : []
    content {
      inline = [
        "$msi = Get-ChildItem -Path 'C:\\ProgramData\\pvepack' -Filter '*.msi' | Select-Object -First 1; if (-not $msi) { throw 'cloudbase-init MSI was not staged' }; $argList = '/i \"' + $msi.FullName + '\" /qn /norestart'; $p = Start-Process msiexec.exe -ArgumentList $argList -Wait -PassThru; exit $p.ExitCode",
      ]
    }
  }

  dynamic "provisioner" {
    labels   = ["windows-restart"]
    for_each = local.customized ? [1] : []
    content {
      restart_timeout = "30m"
    }
  }

  # Configure (not apply) Windows Update: auto-install security/critical updates
  # and pin the feature release, so the deployed VM patches itself without the
  # template build waiting on a download. var.update_passes >= 1 opts into
  # baking updates in during the build instead.
  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.customized ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/configure-windows-update.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/configure-windows-update.ps1"
    }
  }

  # WUA is intentionally category-allowlisted: security, critical, definition
  # and rollup updates only. The script writes its own 0600-equivalent guest
  # evidence before each bounded scan/install pass. These blocks run only when
  # var.update_passes >= 1 (opt-in pre-patching); the default is configure-only.
  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.upd1 ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/apply-security-updates.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/apply-security-updates.ps1"
      environment_vars  = ["PVEPACK_UPDATE_PASS=1"]
    }
  }

  dynamic "provisioner" {
    labels   = ["windows-restart"]
    for_each = local.upd2 ? [1] : []
    content {
      restart_timeout = "30m"
    }
  }

  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.upd2 ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/apply-security-updates.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/apply-security-updates.ps1"
      environment_vars  = ["PVEPACK_UPDATE_PASS=2"]
    }
  }

  dynamic "provisioner" {
    labels   = ["windows-restart"]
    for_each = local.upd3 ? [1] : []
    content {
      restart_timeout = "30m"
    }
  }

  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.upd3 ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/apply-security-updates.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/apply-security-updates.ps1"
      environment_vars  = ["PVEPACK_UPDATE_PASS=3"]
    }
  }

  dynamic "provisioner" {
    labels   = ["windows-restart"]
    for_each = local.upd4 ? [1] : []
    content {
      restart_timeout = "30m"
    }
  }

  # The fourth scan does not install: a remaining allowed update is evidence
  # that convergence exceeded the fixed, reviewable update budget.
  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.upd4 ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/apply-security-updates.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/apply-security-updates.ps1"
      environment_vars  = ["PVEPACK_UPDATE_PASS=4", "PVEPACK_UPDATE_FINAL=true"]
    }
  }

  dynamic "provisioner" {
    labels   = ["powershell"]
    for_each = local.customized ? [1] : []
    content {
      script            = "${path.root}/${var.os_dir}/apply-lightweight-profile.ps1"
      elevated_user     = var.winrm_username
      elevated_password = var.winrm_password
      remote_path       = "C:/ProgramData/pvepack/apply-lightweight-profile.ps1"
      environment_vars  = ["PVEPACK_PROFILE=${var.profile}"]
    }
  }

  # Installation-only packs have no cloudbase/update/lightweight stages, but the
  # in-guest virtio/QGA MSIs installed by the SYSTEM bootstrap may still request
  # a reboot (3010). Reboot once before sealing so sysprep never runs with a
  # pending driver-install reboot. Customized packs already restart above.
  dynamic "provisioner" {
    labels   = ["windows-restart"]
    for_each = local.customized ? [] : [1]
    content {
      restart_timeout = "30m"
    }
  }

  # Sysprep shuts the guest down. Packer's PowerShell provisioner has no
  # expect_disconnect; pvepack therefore runs Packer with -on-error=abort and
  # recovers the stopped VM into a template after this step. Removing the build
  # account severs Packer's WinRM channel mid-run, so the provisioner's upload
  # retry loop cannot recover: cap it at 1m instead of Packer's 5m default so
  # the expected disconnect is reported quickly. The elevated scheduled task
  # keeps running and completes sysprep.
  provisioner "powershell" {
    script              = "${path.root}/${var.os_dir}/seal-sysprep.ps1"
    elevated_user       = var.winrm_username
    elevated_password   = var.winrm_password
    remote_path         = "C:/ProgramData/pvepack/seal-sysprep.ps1"
    environment_vars    = ["PVEPACK_BUILD_NETWORK_MODE=${var.build_network_mode}"]
    start_retry_timeout = "1m"
  }
}
