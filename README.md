# pvepack

> Reproducible Proxmox VE templates from official Windows and Linux media with
> Packer — unattended, sealed, generalized and Cloud-Init-ready.

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)]()
[![Packer](https://img.shields.io/badge/packer-1.16.2-02A8EF)]()
[![Proxmox VE](https://img.shields.io/badge/proxmox%20VE-9.x-orange)]()
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

> **Run it on the Proxmox VE node.** pvepack writes into the node's own ISO store,
> uses a local Packer and drives the local Proxmox API. SSH or console into the
> node as `root`; running it from a workstation or another VM is not supported.

## What it does

- Builds Windows 10/11 and Debian templates from **official media only**: no
  modified ISOs, no activation bypass, no removal of Edge, Defender, Firewall or
  Windows Update.
- Is **data-first**: releases, ISO pins, build assets and hardware defaults are
  YAML files under `catalog/`. Updating a URL or adding a template is a data
  edit, not a code change.
- **Seals** the guest (`sysprep /generalize` for Windows, preseed + cleanup for
  Debian), removes the build account and the WinRM listener, then converts the
  stopped VM into a Proxmox template with a Cloud-Init drive.

> **Windows media is evaluation media.** The pinned ISOs come from the Microsoft
> Evaluation Center, so Windows templates and their clones run on a licence that
> expires (90 days for the LTSC client builds, 180 for Server). Pin your
> VLSC/retail media or activate each clone before production use.

## Supported templates

| Template | Mode | Hardware | Cloud-Init |
|---|---|---|---|
| Windows 11 Enterprise LTSC 2024 | customized · `standard`/`lightweight` | TPM 2.0 + Secure Boot | `configdrive2` → Administrator |
| Windows 10 Enterprise LTSC 2021 | customized · `standard`/`lightweight` | — | `configdrive2` → Administrator |
| Windows Server 2025 | installation-only | Standard (Desktop Experience) | none (OOBE) |
| Windows Server 2019 | installation-only | Standard (Desktop Experience) | none (OOBE) |
| Windows Server 2016 | installation-only | Standard (Desktop Experience) | none (OOBE) |
| Debian 13 (Trixie, GNOME) | customized | UEFI, no TPM | `nocloud` → user/password |

The template name is `<short_name>[-<profile>]`, set per release in the catalog
(e.g. `Win10-LTSC2021-lightweight`, `Win11-LTSC2024-standard`,
`Windows-Server-2025`, `Debian13`).

## How a build runs

`pvepack build <release>` renders the answer files, starts Packer against the
Proxmox API, and lets the guest install itself. The seal powers the guest off
while Packer is still connected, so Packer exits non-zero: pvepack detects that
shutdown, recovers the stopped VM, attaches the Cloud-Init drive and converts it
to a template. `template created` is the success line — the Packer error at the
end of the log is expected.

## Requirements

On the PVE node: ISO (`local`) and VM image (`local-lvm`) storage, a Linux
bridge (`vmbr0`), `xorriso`, Python 3.11+, and internet access for the first run
(the launcher downloads its Python packages and the pinned Packer).

Create a scoped API token once, as root:

```bash
pveum user add pvepack@pve --comment "pvepack automation"
pveum role add PackerImageBuild --privs "Datastore.Allocate Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit SDN.Use Sys.Audit VM.Allocate VM.Audit VM.Config.CDROM VM.Config.CPU VM.Config.Cloudinit VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.Console VM.GuestAgent.Audit VM.PowerMgmt"
pveum aclmod / --user pvepack@pve --role PackerImageBuild
pveum user token add pvepack@pve build --privsep 0   # prints the secret ONCE
```

`--privsep 0` is required so the token inherits the user's privileges.

The build VM takes its address from **DHCP on `PVE_BRIDGE`**. The Debian build
also needs internet (it pulls `cloud-init`/`curl` from `deb.debian.org`), and
serves its preseed — which contains the build password — over plain HTTP on that
bridge, so prefer a bridge isolated from production.

## Quick start

```bash
git clone https://github.com/sy3omda/pvepack.git /root/pvepack
cd /root/pvepack

./pvepack setup                     # write ./.pvepack/pvepack.env (0600)
./pvepack doctor                    # every row must be ok

./pvepack media download win10-ltsc2021-eval-en-us
./pvepack media download win11-ltsc2024-eval-en-us
./pvepack media download win-server-2016-eval-en-us
./pvepack media download win-server-2019-eval-en-us
./pvepack media download win-server-2025-eval-en-us
./pvepack media download debian-13.7-amd64-dvd-1
./pvepack media download --asset virtio-win        # → ISO store
./pvepack media download --asset cloudbase-init    # → .pvepack/assets/

./pvepack build windows-11-ltsc2024 --profile lightweight --yes
```

The first `./pvepack` call creates a runtime directory at `./.pvepack`
(gitignored, override with `PVEPACK_HOME`) holding the Python venv, the pinned
Packer, the build assets and the deployment config. `PVEPACK_ROOT` is exported by
the launcher, so the CLI reads the checkout's data from any working directory.

If a build is interrupted, run `./pvepack status` for the last run and read
`<state dir>/builds/<run>/packer.log`. `./pvepack phases` prints the runbook and
`./pvepack --help` lists every command.

## Configure

`pvepack setup` writes `./.pvepack/pvepack.env` (0600). To validate an existing
file without writing: `./pvepack setup --check --env-file config/pvepack.env.example`.
Resolution order:
`PVEPACK_ENV_FILE` → `./.env` → `./.pvepack/pvepack.env` → `/etc/pvepack/pvepack.env`.

| Key | Default | Meaning |
|---|---|---|
| `PVE_URL` | — | API URL (…/api2/json) |
| `PVE_NODE` | `pve` | target node |
| `PVE_AUTH_MODE` | `token` | `token` or `password` |
| `PVE_TOKEN_ID` / `PVE_TOKEN_SECRET` | — | token credentials |
| `PVE_USERNAME` / `PVE_PASSWORD` | — | password credentials |
| `PVE_TLS_VERIFY` | `true` | verify the PVE certificate |
| `PVE_CA_BUNDLE` | — | private CA, used by the CLI and by Packer |
| `PVE_ISO_STORAGE` / `PVE_VM_STORAGE` | `local` / `local-lvm` | storages |
| `PVE_BRIDGE` / `PVE_VLAN` | `vmbr0` / — | build NIC |
| `PVE_TEMPLATE_VMID_RANGE` | `9100-9199` | template allocation range |
| `ISO_INBOX` | `/var/lib/vz/template/iso` | ISO store |
| `PVEPACK_STATE_DIR` | `/var/lib/pvepack/state` | logs, plans, var-files |

`-v` logs API requests and build steps, `-vv` adds debug output.

## Build

```bash
./pvepack build windows-11-ltsc2024 --profile lightweight --yes
./pvepack build windows-server-2025 --yes          # installation-only, no profile
./pvepack build debian-13 --yes
```

- `--profile standard|lightweight` — lightweight disables the consumer/Spotlight
  policies, removes the allowlisted consumer apps, OneDrive and hibernation, and
  turns off fast startup. It never touches Windows Update, Defender, Firewall or
  Edge; the allowlist lives in `packer/os/<release-id>/apply-lightweight-profile.ps1`, and each action's
  outcome is written to the log as `pvepack-profile-report:` JSON.
- `--dry-run` — preflight and render the answer files, creates no VM and writes
  no secrets.
- `--update-passes N` — bake Windows updates into the image (0 = configure only).
- `--replace` — rebuild a template that already exists (see below).

## Use a template

Clone it in the Proxmox UI or with `qm clone <id> <newid> --full`; the template
already has `ipconfig0 ip=dhcp` and a Cloud-Init drive.

| Cloud-Init field | Windows 10/11 clone | Debian clone |
|---|---|---|
| **User** | ignored — cloudbase-init targets the built-in **Administrator** | created/updated |
| **Password** | applied to **Administrator** | applied to the user |
| **IP config** | `ip=dhcp`; set a static address per clone if needed | same |
| **SSH key** | ignored (no SSH server) | appended to `authorized_keys` |
| **Upgrade packages** | `ciupgrade=0` | `ciupgrade=0` |

- Windows 11 24H2 still shows the OOBE "Who's going to use this device?" page;
  complete it once. The Administrator password from Cloud-Init works.
- The Server templates (2016, 2019, 2025) are installation-only: no Cloud-Init
  drive; set the Administrator password in the OOBE.
- Clones have no WinRM listener and no build account; use the PVE console or
  enable RDP yourself.

## Rebuild a template

A build never overwrites an existing template: preflight fails if a template with
the same name exists and tells you its VMID. Add `--replace` to rebuild it — the
old template is destroyed only after the new one has been built and verified, so
a failed rebuild keeps the working template.

```bash
./pvepack build windows-11-ltsc2024 --profile lightweight --replace --yes
```

## Catalog pins

Every download is pinned under `catalog/`. Update the pin when the vendor ships a
new build; no code changes are needed.

| What | File | Fields |
|---|---|---|
| ISO (Windows/Debian) | `catalog/media/<id>.yaml` | `file_name`, `url` (+ `evaluation_only: true`) |
| cloudbase-init MSI | `catalog/software/cloudbase-init.yaml` | `version`, `file_name`, `url` |
| virtio-win ISO | `catalog/software/virtio-win.yaml` | `version`, `file_name`, `url` |

Trust model: pvepack checks that the file is present and that the download host
matches the pinned URL (redirects to another host are refused). It does not
compare checksums, so verify media yourself if you need byte-exact ISOs.

## Adding a template

1. `catalog/media/<media-id>.yaml` — the ISO pin (`id`, `release`, `file_name`,
   `url`).
2. `catalog/releases/<release-id>.yaml` — the release (`id`, `display_name`,
   `short_name`, `family`, `edition`, `mode`, `media`, `profiles`, `hardware`).
3. `packer/os/<release-id>/` — copy an existing overlay and change only what
   differs (`Autounattend.xml` edition, Windows Update product). The
   `bootstrap-*`, `seal-sysprep.ps1`, `sysprep-unattend.xml` and
   `cloudbase-init*.conf` files usually copy as-is.

A different Linux distribution also needs a code change (the new `family` must
be accepted by `Release.is_linux`) plus a `packer/linux` overlay, because the
Linux pack is a separate SSH/preseed build.

## Known limitations

- **Evaluation media** for Windows (see the caveat above).
- **No checksum verification** — presence plus pinned host only.
- **One node and native storages** — no cluster or remote storage support.
- **DHCP build network**, and the Debian preseed is served over HTTP on it.
- **Boot timing is heuristic** — timed key presses hit the Windows CD prompt and
  the Debian GRUB menu; a very slow or very fast node can miss it.
- **Run directories are not pruned** — delete old `state/builds/<run>` yourself.

## Before production

1. `./pvepack doctor` is all green.
2. Each template you rely on has been built and clone-tested on that node.
3. Windows licensing is decided (VLSC/retail media or per-clone activation).
4. The build bridge is isolated and the API token is scoped and rotated.

## Development

```bash
make check              # ruff + mypy + pytest
make packer-validate    # packer validate: Windows, installation-only, Linux
```

## License

MIT — see [LICENSE](LICENSE). Upstream credits in [NOTICE](NOTICE).
