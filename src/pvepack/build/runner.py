"""Live build execution: run Packer, keep a private log, verify the template.

This is the only module allowed to trigger mutating Proxmox operations, and it
does so exclusively through Packer after the operator confirms a live run. The
post-build verification is read-only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pvepack.build.plan import BuildPlan, write_var_file
from pvepack.config.models import Settings
from pvepack.errors import BuildError, PveApiError
from pvepack.packer.runner import ensure_plugins, find_packer
from pvepack.paths import repo_root
from pvepack.proxmox.client import ProxmoxClient

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts
    fcntl = None  # type: ignore[assignment]

ClientFactory = Callable[[Settings], ProxmoxClient]
logger = logging.getLogger('pvepack.build')


@contextmanager
def _build_lock(settings: Settings) -> Iterator[None]:
    """One live build per build host; concurrent builds collide on VMIDs/ISO names."""
    lock_dir = settings.state_dir.expanduser() / 'locks'
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / 'build.lock'
    with lock_path.open('a+') as handle:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BuildError(
                    f'another live build is already running (lock: {lock_path}); wait for it to finish'
                ) from None
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


DEFAULT_BUILD_TIMEOUT = 4 * 60 * 60  # seconds; Win10 LTSC 2021 update passes are slow
PackerRunner = Callable[[list[str], Path, Path, int], int]
_ANSI = re.compile(r'\x1b\[[0-9;]*m')
_UPLOADED_ISO = re.compile(r'Uploaded ISO to (\S+)')
# A seal provisioner that started, and the last progress line it can emit to
# Packer before sysprep shuts the guest down.
_SEAL_STARTED = re.compile(
    r'Provisioning with (?:powershell|shell) script:.*(?:seal-sysprep\.ps1|shutdown\.sh)'
)
_SEAL_SYSPREP = re.compile(r'Running: sysprep\.exe')
_PROFILE_REPORT = re.compile(r'pvepack-profile-report: (\{.*\})')


def _uploaded_isos(log_path: Path) -> list[str]:
    if not log_path.is_file():
        return []
    text = _ANSI.sub('', log_path.read_text(encoding='utf-8', errors='replace'))
    return sorted(set(_UPLOADED_ISO.findall(text)))


def _delete_generated_isos(
    settings: Settings,
    log_path: Path,
    client_factory: ClientFactory | None = None,
) -> None:
    """Best-effort deletion of the answer CD(s) Packer uploaded for this run."""
    volids = [
        volid for volid in _uploaded_isos(log_path)
        if volid.startswith(f'{settings.pve_iso_storage}:iso/')
    ]
    if not volids:
        return
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    try:
        for volid in volids:
            try:
                client.request(
                    'DELETE',
                    f'nodes/{settings.pve_node}/storage/{settings.pve_iso_storage}/content/{volid}',
                )
            except Exception:  # noqa: BLE001 - Packer may already have removed it
                logger.debug('could not delete generated ISO %s', volid, exc_info=True)
    finally:
        client.close()


def _cleanup_failed_vm(
    settings: Settings,
    vmid: int,
    vm_name: str,
    client_factory: ClientFactory | None = None,
) -> None:
    """Best-effort removal of a VM left behind by an aborted Packer run."""
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    node = settings.pve_node
    try:
        try:
            config = client.request('GET', f'nodes/{node}/qemu/{vmid}/config')
        except Exception:  # noqa: BLE001 - no VM means nothing to clean
            return
        if not isinstance(config, dict) or int(config.get('template', 0) or 0) == 1:
            return
        if str(config.get('name', '')) != vm_name:
            return
        status = client.request('GET', f'nodes/{node}/qemu/{vmid}/status/current')
        if isinstance(status, dict) and status.get('status') != 'stopped':
            upid = client.request('POST', f'nodes/{node}/qemu/{vmid}/status/stop')
            _wait_task(client, node, str(upid))
        upid = client.request('DELETE', f'nodes/{node}/qemu/{vmid}')
        _wait_task(client, node, str(upid))
    except Exception:  # noqa: BLE001 - cleanup must not mask the build error
        logger.warning('could not clean up VM %s after a failed build', vmid, exc_info=True)
    finally:
        client.close()


LineSink = Callable[[str], None]
EventSink = Callable[[str], None]


@dataclass
class BuildOutcome:
    returncode: int
    log_path: Path
    template_verified: bool
    template_detail: str
    # Packer exits non-zero after sysprep shuts the guest down and severs its
    # WinRM channel; the stopped VM was still recovered into a template.
    seal_recovered: bool = False
    # Parsed apply-lightweight-profile.ps1 report, when the release has one.
    profile_report: dict[str, Any] | None = None


def _profile_report(log_text: str) -> dict[str, Any] | None:
    """Read the profile report the guest echoed into the Packer log."""
    match = _PROFILE_REPORT.search(log_text)
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _stream_to_log(
    argv: list[str],
    cwd: Path,
    log_path: Path,
    timeout: int,
    on_line: LineSink | None = None,
    env: dict[str, str] | None = None,
) -> int:
    """Run a command, tee timestamped stdout+stderr into ``log_path``, return its code.

    A watchdog thread enforces ``timeout`` while the output is streaming: reading
    ``process.stdout`` blocks until the child exits, so a plain ``process.wait(
    timeout=...)`` after the loop would never fire. Every line is prefixed with
    ``[HH:MM:SS]`` so a long-running phase (e.g. the security-update pass) can be
    timed from the log.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    except OSError as error:
        raise BuildError(f'cannot create the build log {log_path}: {error}') from error
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as log:
            try:
                process = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=env,
                )
            except OSError as error:
                raise BuildError(f'cannot run {argv[0]}: {error}') from error
            deadline = time.monotonic() + timeout
            timed_out = False

            def _watchdog() -> None:
                nonlocal timed_out
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        timed_out = True
                        process.kill()
                        return
                    time.sleep(2.0)

            watcher = threading.Thread(target=_watchdog, daemon=True)
            watcher.start()
            try:
                assert process.stdout is not None
                try:
                    for line in process.stdout:
                        stamped = f'[{time.strftime("%H:%M:%S")}] {line}'
                        log.write(stamped)
                        log.flush()
                        if on_line is not None:
                            on_line(stamped.rstrip())
                except KeyboardInterrupt:
                    # Ctrl-C must not leave Packer (and its QEMU VM) running.
                    process.kill()
                    process.wait()
                    raise
            finally:
                if process.stdout is not None:
                    process.stdout.close()
            returncode = process.wait()
            watcher.join(timeout=5)
            if timed_out:
                raise BuildError(f'packer build timed out after {timeout}s; see {log_path}')
            return returncode
    finally:
        os.chmod(log_path, 0o600)


def verify_template(
    settings: Settings,
    vmid: int,
    expected_name: str | None = None,
    client_factory: ClientFactory | None = None,
) -> tuple[bool, str]:
    """Read-only check that the VM exists, is a template and has the expected ID."""
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    try:
        config = client.request('GET', f'nodes/{settings.pve_node}/qemu/{vmid}/config')
        if not isinstance(config, dict):
            return False, f'VM {vmid} config unavailable'
        if int(config.get('template', 0) or 0) != 1:
            return False, f'VM {vmid} exists but is not a template'
        name = str(config.get('name') or config.get('description') or '')
        if expected_name is not None and name != expected_name:
            return False, f'VM {vmid} is a template named {name!r}, expected {expected_name!r}'
        return True, f'VM {vmid} is a template ({name})'
    except Exception as error:  # noqa: BLE001 - reported as the verification result
        return False, f'cannot verify VM {vmid}: {error}'
    finally:
        client.close()


def _wait_task(client: ProxmoxClient, node: str, upid: str, timeout: float = 600.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        data = client.request('GET', f'nodes/{node}/tasks/{upid}/status')
        if isinstance(data, dict) and data.get('status') == 'stopped':
            if str(data.get('exitstatus')) != 'OK':
                raise PveApiError(f'PVE task {upid} failed: {data.get("exitstatus")}', path=upid)
            return
        if time.monotonic() >= deadline:
            raise PveApiError(f'PVE task {upid} did not finish in {timeout:.0f}s', path=upid)
        time.sleep(2.0)


def _wait_vm_stopped(
    settings: Settings,
    vmid: int,
    *,
    timeout: float = 600.0,
    poll: float = 5.0,
    client_factory: ClientFactory | None = None,
) -> bool:
    """Poll until the sealed VM is stopped, or the timeout elapses.

    The seal script removes the build account while Packer's elevated
    provisioner is still connected, so Packer can abort with a WinRM 401 before
    the still-running seal finishes ``sysprep /shutdown``. Waiting here lets
    that shutdown land so the stopped VM is converted instead of destroyed.
    """
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                status = client.request(
                    'GET', f'nodes/{settings.pve_node}/qemu/{vmid}/status/current'
                )
                if isinstance(status, dict) and status.get('status') == 'stopped':
                    return True
            except PveApiError:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)
    finally:
        client.close()


def finalize_template(
    settings: Settings,
    vmid: int,
    expected_name: str | None = None,
    client_factory: ClientFactory | None = None,
    description: str | None = None,
    timeout: float = 15 * 60,
    cloud_init: bool = True,
    cloud_init_type: str = 'configdrive2',
) -> tuple[bool, str]:
    """Detach build media, attach cloud-init and convert the sealed VM to a template."""
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    node = settings.pve_node
    deadline = time.monotonic() + timeout
    try:
        config = client.request('GET', f'nodes/{node}/qemu/{vmid}/config')
        if not isinstance(config, dict):
            return False, f'VM {vmid} config unavailable'
        name = str(config.get('name') or '')
        if expected_name is not None and name != expected_name:
            return False, f'VM {vmid} is named {name!r}, expected {expected_name!r}'
        if int(config.get('template', 0) or 0) == 1:
            return True, f'VM {vmid} is already a template ({name})'
        cd_keys: list[str] = [
            key for key, value in config.items()
            if key.startswith(('ide', 'sata', 'scsi')) and 'media=cdrom' in str(value)
        ]
        if cd_keys:
            client.request(
                'PUT', f'nodes/{node}/qemu/{vmid}/config', data={'delete': ','.join(cd_keys)}
            )
        boot = str(config.get('boot', ''))
        if cd_keys and ('ide' in boot or 'sata' in boot):
            client.request(
                'PUT', f'nodes/{node}/qemu/{vmid}/config', data={'boot': 'order=scsi0;net0'}
            )
        while True:
            status = client.request('GET', f'nodes/{node}/qemu/{vmid}/status/current')
            state = status.get('status') if isinstance(status, dict) else None
            if state == 'stopped':
                break
            if time.monotonic() >= deadline:
                return False, f'VM {vmid} did not stop before template conversion'
            time.sleep(3.0)
        if description:
            client.request(
                'PUT', f'nodes/{node}/qemu/{vmid}/config', data={'description': description}
            )
        # Without a metadata drive a clone gets no Proxmox user/password/
        # hostname/network. Windows cloudbase-init reads configdrive2; Linux
        # cloud-init reads the PVE NoCloud (cidata) volume. Installation-only
        # packs keep their first-boot OOBE.
        if cloud_init:
            updates: dict[str, object] = {'ciupgrade': '0'}
            # Clones inherit this; a static address is set on the clone.
            if not str(config.get('ipconfig0', '')).strip():
                updates['ipconfig0'] = 'ip=dhcp'
            if not any('cloudinit' in str(value) for value in config.values()):
                used_ide = {key for key in config if key.startswith('ide') and key not in cd_keys}
                for index in range(4):
                    slot = f'ide{index}'
                    if slot in used_ide:
                        continue
                    updates[slot] = f'{settings.pve_vm_storage}:cloudinit'
                    updates['citype'] = cloud_init_type
                    break
            client.request('PUT', f'nodes/{node}/qemu/{vmid}/config', data=updates)
        upid = client.request('POST', f'nodes/{node}/qemu/{vmid}/template')
        _wait_task(client, node, str(upid), timeout=timeout)
        verified, detail = verify_template(
            settings, vmid, expected_name=expected_name, client_factory=client_factory
        )
        return verified, detail
    except Exception as error:  # noqa: BLE001 - reported as the conversion result
        return False, f'cannot convert VM {vmid} to a template: {error}'
    finally:
        client.close()


def _destroy_template(
    settings: Settings,
    vmid: int,
    client_factory: ClientFactory | None = None,
) -> None:
    """Best-effort removal of the template this ``--replace`` build superseded."""
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    node = settings.pve_node
    try:
        upid = client.request('DELETE', f'nodes/{node}/qemu/{vmid}')
        _wait_task(client, node, str(upid))
        logger.info('removed superseded template %s', vmid)
    except Exception:  # noqa: BLE001 - the new template already exists
        logger.warning('could not remove superseded template %s', vmid, exc_info=True)
    finally:
        client.close()


def _template_description(plan: BuildPlan) -> str:
    lines = [
        'pvepack template',
        f'release: {plan.release.display_name}',
        f'profile: {plan.profile}',
        f'built: {datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")}',
        f'run: {plan.run_id}',
    ]
    if plan.media.evaluation_only:
        lines.append('media: evaluation - activate the clone or use retail media in production')
    return '\n'.join(lines)


def _packer_env(settings: Settings, run_dir: Path) -> dict[str, str] | None:
    """Child environment for Packer, trusting ``PVE_CA_BUNDLE`` when configured.

    The Packer plugin talks to the same PVE endpoint as pvepack, so a private CA
    must be visible to it too. Go reads ``SSL_CERT_FILE`` instead of the system
    store, therefore the system bundle is concatenated with the operator CA
    rather than replacing it. Trusting HashiCorp downloads during ``packer init``
    is unaffected: this environment only covers the build child.
    """
    if settings.pve_ca_bundle is None:
        return None
    try:
        parts = []
        system = Path('/etc/ssl/certs/ca-certificates.crt')
        if system.is_file():
            parts.append(system.read_bytes())
        parts.append(settings.pve_ca_bundle.read_bytes())
    except OSError as error:
        raise BuildError(f'cannot read PVE_CA_BUNDLE {settings.pve_ca_bundle}: {error}') from error
    bundle = run_dir / 'ca-bundle.pem'
    bundle.write_bytes(b'\n'.join(parts))
    os.chmod(bundle, 0o600)
    env = dict(os.environ)
    env['SSL_CERT_FILE'] = str(bundle)
    return env


def run_live_build(
    plan: BuildPlan,
    settings: Settings,
    *,
    packer_dir: Path | None = None,
    timeout: int | None = None,
    runner: PackerRunner | None = None,
    client_factory: ClientFactory | None = None,
    on_line: LineSink | None = None,
    on_event: EventSink | None = None,
) -> BuildOutcome:
    """Render inputs are already on disk; invoke Packer and verify the template."""
    if plan.failed:
        raise BuildError('build plan has failed checks; fix them before a live run')
    if timeout is None:
        configured = os.environ.get('PVEPACK_BUILD_TIMEOUT')
        try:
            timeout = int(configured) if configured else DEFAULT_BUILD_TIMEOUT
        except ValueError:
            raise BuildError(
                f'PVEPACK_BUILD_TIMEOUT must be an integer number of seconds, got {configured!r}'
            ) from None
    binary = find_packer()
    if binary is None:
        raise BuildError('packer is not installed on PATH')
    directory = (packer_dir or (repo_root() / 'packer')).resolve()
    # Packer runs with the HCL directory as cwd, so every input path must be
    # absolute or it is resolved against packer/ instead of the repo root.
    plan.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = plan.run_dir / 'packer.log'
    # The lock covers planning-side VMID re-check, the Packer run and the
    # template conversion: releasing it after Packer exits would let a second
    # build finalize the same VM.
    # The VMID is allocated during planning, before this lock, so a concurrent
    # run can still pick the same one. Packer then fails to create an existing
    # VMID, and finalize/verify reject any VM whose name is not this plan's, so
    # the second build cannot reconfigure or finalize the first build's VM.
    with _build_lock(settings):
        var_file = write_var_file(plan, settings).resolve()
        argv = [binary, 'build', '-on-error=abort', '-var-file', str(var_file), str(directory)]
        logger.info('packer build: %s', ' '.join(argv))
        try:
            if runner is not None:
                returncode = runner(argv, directory, log_path, timeout)
            else:
                ensure_plugins(directory)
                returncode = _stream_to_log(
                    argv,
                    directory,
                    log_path,
                    timeout,
                    on_line,
                    env=_packer_env(settings, plan.run_dir),
                )
        except BuildError:
            logger.warning('build aborted; cleaning up VM %s', plan.vmid)
            _cleanup_failed_vm(settings, plan.vmid, plan.vm_name, client_factory)
            _delete_generated_isos(settings, log_path, client_factory)
            raise
        except KeyboardInterrupt:
            logger.warning('build interrupted; cleaning up VM %s', plan.vmid)
            _cleanup_failed_vm(settings, plan.vmid, plan.vm_name, client_factory)
            _delete_generated_isos(settings, log_path, client_factory)
            raise BuildError('build interrupted; the partial VM was removed') from None
        logger.info('packer exited with %s', returncode)

        log_text = log_path.read_text(encoding='utf-8', errors='replace') if log_path.is_file() else ''
        profile_report = _profile_report(log_text)
        sealed = bool(_SEAL_SYSPREP.search(log_text))
        if not sealed and _SEAL_STARTED.search(log_text):
            # The seal removes the build account (Packer's WinRM user), so its
            # progress after that point never reaches the log. The elevated task
            # keeps running; if the VM stopped, sysprep completed its shutdown.
            if on_event is not None:
                if plan.release.is_linux:
                    on_event(
                        'shutdown started: the guest removes the build account and powers off; '
                        'waiting for it to stop (up to 10 minutes)'
                    )
                else:
                    on_event(
                        'seal started: the guest removes WinRM and its build account, then runs '
                        'sysprep; waiting for it to power off (up to 10 minutes)'
                    )
            sealed = _wait_vm_stopped(settings, plan.vmid, client_factory=client_factory)
            if on_event is not None:
                if sealed:
                    on_event('guest powered off' if plan.release.is_linux else 'guest powered off after sysprep')
                else:
                    on_event('guest did not power off within 10 minutes; leaving it for inspection')
        recovered = sealed and returncode != 0
        verified, detail = False, 'build did not finish; template not verified'
        if returncode == 0 or sealed:
            if on_event is not None:
                on_event(f'converting VM {plan.vmid} to a template')
            verified, detail = finalize_template(
                settings,
                plan.vmid,
                expected_name=plan.vm_name,
                client_factory=client_factory,
                description=_template_description(plan),
                cloud_init=not plan.release.is_installation_only,
                cloud_init_type='nocloud' if plan.release.is_linux else 'configdrive2',
            )
        if not verified:
            detail = f'{detail}; VM {plan.vmid} was left in place for inspection'
        summary = {
            'run_id': plan.run_id,
            'release': plan.release.id,
            'profile': plan.profile,
            'vmid': plan.vmid,
            'vm_name': plan.vm_name,
            'packer_returncode': returncode,
            'seal_recovered': recovered,
            'template_verified': verified,
            'template_detail': detail,
            'profile_report': profile_report,
            'replaced_vmid': plan.replace_vmid if verified else None,
            'log': log_path.name,
            'finished_at': datetime.now(UTC).isoformat(),
        }
        summary_path = plan.run_dir / 'build.json'
        summary_path.write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        os.chmod(summary_path, 0o600)
        if returncode != 0 and not verified:
            _cleanup_failed_vm(settings, plan.vmid, plan.vm_name, client_factory)
            _delete_generated_isos(settings, log_path, client_factory)
            raise BuildError(f'packer build failed (exit {returncode}); see {log_path}')
        if verified and plan.replace_vmid is not None and plan.replace_vmid != plan.vmid:
            _destroy_template(settings, plan.replace_vmid, client_factory)
        _delete_generated_isos(settings, log_path, client_factory)
        # The var-file carries the PVE token secret; the log and plan.json keep
        # everything needed to review a successful run.
        var_file.unlink(missing_ok=True)
    return BuildOutcome(
        returncode, log_path, verified, detail, seal_recovered=recovered, profile_report=profile_report
    )
