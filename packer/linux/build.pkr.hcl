build {
  sources = ["source.proxmox-iso.linux"]

  # Install/configure the guest (qemu-guest-agent, cloud-init datasource).
  provisioner "shell" {
    script = "${var.answer_dir}/finish.sh"
  }

  # Scrub build identity: machine-id, SSH host keys, cloud-init state, logs.
  provisioner "shell" {
    script = "${var.answer_dir}/cleanup.sh"
  }

  # Remove the build account and power the VM off.  Packer's SSH channel dies
  # with the VM, so pvepack recovers the stopped VM and finalizes the template.
  provisioner "shell" {
    script = "${var.answer_dir}/shutdown.sh"
  }
}
