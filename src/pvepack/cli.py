"""pvepack CLI: setup, doctor, list, media and Packer validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from pvepack import __version__
from pvepack.assets import SoftwarePin, asset_path, download_asset, load_software, verify_asset
from pvepack.build.plan import plan_build, write_plan, write_var_file
from pvepack.build.runner import run_live_build
from pvepack.catalog.loader import load_releases
from pvepack.config.loader import load_settings
from pvepack.config.models import Settings
from pvepack.console import launch_console, should_launch_console
from pvepack.doctor import run_doctor
from pvepack.errors import ConfigError, PvepackError
from pvepack.logging import setup_logging
from pvepack.media.download import download_media, verify_existing
from pvepack.media.inbox import find_complete, part_path, scan_inbox, sha256_file
from pvepack.media.loader import get_media, load_media
from pvepack.packer.runner import validate_packer
from pvepack.paths import repo_root
from pvepack.progress import DownloadProgress, format_size
from pvepack.setup.wizard import run_setup
from pvepack.status import collect_status, render_status

console = Console()

EPILOG = '''
[bold]Examples[/bold]

  pvepack setup                         interactive deployment file
  pvepack setup --env-file config.env   validate and install a file
  pvepack doctor                        full read-only preflight
  pvepack build windows-11-ltsc2024 --dry-run   preflight + render answer files
  pvepack list                          catalog releases
  pvepack media scan --select           choose an ISO already in the inbox
  pvepack media download <media-id>     download an official ISO
  pvepack packer validate               validate the Packer skeleton
  pvepack                               interactive console (TTY only)

[bold]Completion[/bold]

  pvepack --install-completion          install shell completion
  pvepack --show-completion             print the completion script

[bold]Verbosity[/bold]

  -q, --quiet                           hide progress and Packer phase output
  -v, --verbose                         log API requests and build steps; -vv debug
'''

app = typer.Typer(
    add_completion=True,
    no_args_is_help=False,
    rich_markup_mode='rich',
    context_settings={'help_option_names': ['-h', '--help']},
    help='Build templates from official media (Windows and Debian).',
    epilog=EPILOG,
)
packer_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode='rich',
    help='Packer HCL validation.',
)
media_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode='rich',
    help='Media inbox: scan, download, verify.',
)
app.add_typer(packer_app, name='packer')
app.add_typer(media_app, name='media')


PROGRESS_ENABLED = True


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    verbose: int = typer.Option(
        0,
        '--verbose',
        '-v',
        count=True,
        help='Increase logging: -v shows requests/timing, -vv shows debug detail.',
    ),
    quiet: bool = typer.Option(
        False,
        '--quiet',
        '-q',
        help='Hide download progress (progress is on by default).',
    ),
) -> None:
    """Proxmox template factory."""
    global PROGRESS_ENABLED
    setup_logging(verbose)
    PROGRESS_ENABLED = not quiet
    if ctx.invoked_subcommand is None:
        if should_launch_console():
            launch_console()
        else:
            typer.echo(ctx.get_help())
        raise typer.Exit()


def _die(error: PvepackError) -> None:
    console.print(f'[red]error:[/red] {error}')
    raise typer.Exit(error.exit_code)


def _complete_release_ids(incomplete: str) -> list[str]:
    try:
        return [release.id for release in load_releases() if release.id.startswith(incomplete)]
    except Exception:  # noqa: BLE001 - completion must never break the shell
        return []


def _complete_media_ids(incomplete: str) -> list[str]:
    try:
        return [pin.id for pin in load_media() if pin.id.startswith(incomplete)]
    except Exception:  # noqa: BLE001
        return []


def _complete_profiles(incomplete: str) -> list[str]:
    try:
        ordered: list[str] = []
        for release in load_releases():
            for profile in release.profiles:
                if profile not in ordered:
                    ordered.append(profile)
    except Exception:  # noqa: BLE001 - completion must never break the shell
        ordered = ['standard', 'lightweight']
    return [profile for profile in ordered if profile.startswith(incomplete)]


def _complete_assets(incomplete: str) -> list[str]:
    return [asset for asset in ('virtio-win', 'cloudbase-init') if asset.startswith(incomplete)]


@app.command(rich_help_panel='Core')
def version() -> None:
    """Print the CLI version."""
    console.print(__version__)


@app.command(rich_help_panel='Core')
def phases() -> None:
    """Print the phased operator runbook: media, assets, trust, build."""
    try:
        release_ids = [release.id for release in load_releases()]
        media_ids = sorted({pin.id for pin in load_media()})
    except Exception:  # noqa: BLE001 - the runbook must print even without a catalog
        release_ids, media_ids = [], []

    table = Table(title='pvepack — phased runbook', border_style='cyan')
    table.add_column('Phase', style='bold', no_wrap=True)
    table.add_column('Command', style='green')

    table.add_row('0 — Deploy', './pvepack setup  →  ./pvepack doctor')
    table.add_row('1 — Media (ISOs)', './pvepack media download <media-id>')
    if media_ids:
        table.add_row('', 'media ids: ' + ', '.join(media_ids))
    table.add_row('2 — Build assets', './pvepack media download --asset virtio-win')
    table.add_row('', './pvepack media download --asset cloudbase-init')
    table.add_row('3 — Check', './pvepack doctor  →  ./pvepack build <release> --dry-run')
    table.add_row('4 — Build', './pvepack build <release> --yes')
    if release_ids:
        table.add_row('', 'releases: ' + ', '.join(release_ids))
    console.print(table)


@app.command('console', rich_help_panel='Core')
def console_command() -> None:
    """Open the interactive console (requires a terminal)."""
    try:
        launch_console()
    except PvepackError as error:
        _die(error)


@app.command('list', rich_help_panel='Core')
def list_releases(json_output: bool = typer.Option(False, '--json', help='Machine-readable output.')) -> None:
    """List catalog releases and their build mode.

    Profiles are shown as standard, lightweight, or none for installation-only releases.
    """
    try:
        releases = load_releases()
    except PvepackError as error:
        _die(error)
        return
    if json_output:
        payload = [
            {
                'id': release.id,
                'display_name': release.display_name,
                'mode': release.mode,
                'edition': release.edition,
                'profiles': release.profiles,
            }
            for release in releases
        ]
        console.print_json(json.dumps(payload))
        return
    table = Table(title='Releases')
    table.add_column('id')
    table.add_column('name')
    table.add_column('mode')
    table.add_column('profiles')
    for release in releases:
        table.add_row(
            release.id,
            release.display_name,
            release.mode,
            ', '.join(release.profiles) or 'none',
        )
    console.print(table)


@app.command(rich_help_panel='Core')
def doctor(
    offline: bool = typer.Option(False, '--offline', help='Skip Proxmox API checks.'),
    json_output: bool = typer.Option(False, '--json', help='Machine-readable output.'),
) -> None:
    """Check the environment, .env, Proxmox and toolchain.

    Read-only. Exits 3 if any check fails; configuration errors exit 2.
    """
    try:
        loaded = load_settings()
    except PvepackError as error:
        _die(error)
        return
    checks = run_doctor(loaded, offline=offline)
    if json_output:
        console.print_json(
            json.dumps([{'name': c.name, 'status': c.status, 'detail': c.detail} for c in checks])
        )
    else:
        table = Table(title='doctor')
        table.add_column('check')
        table.add_column('status')
        table.add_column('detail')
        for check in checks:
            colour = {'ok': 'green', 'warn': 'yellow', 'fail': 'red'}[check.status]
            table.add_row(check.name, f'[{colour}]{check.status}[/{colour}]', check.detail)
        console.print(table)
    if any(check.failed for check in checks):
        raise typer.Exit(3)


@app.command(rich_help_panel='Build')
def build(
    release_id: str = typer.Argument(
        ..., help='Release id from catalog/releases.', autocompletion=_complete_release_ids
    ),
    profile: str = typer.Option(
        'standard', '--profile', help='Build profile.', autocompletion=_complete_profiles
    ),
    dry_run: bool = typer.Option(
        False, '--dry-run', help='Preflight and render answer files only; creates no VM.'
    ),
    vmid: int | None = typer.Option(None, '--vmid', help='Override the template VM ID.'),
    network_mode: str = typer.Option(
        'dhcp', '--network-mode', help='Build networking: dhcp or ephemeral-static.',
        autocompletion=lambda incomplete: [
            mode for mode in ('dhcp', 'ephemeral-static') if mode.startswith(incomplete)
        ],
    ),
    build_ip: str | None = typer.Option(None, '--build-ip', help='Temporary build IPv4/prefix.'),
    build_gateway: str | None = typer.Option(None, '--build-gateway', help='Temporary build IPv4 gateway.'),
    build_dns: str | None = typer.Option(None, '--build-dns', help='Temporary build IPv4 DNS server.'),
    update_passes: int = typer.Option(
        0, '--update-passes', help='Pre-patching passes: 0 = configure-only (default, fast); 1-4 = bake updates in.',
    ),
    replace: bool = typer.Option(
        False,
        '--replace',
        help='Replace an existing template with the same name once the new one is verified.',
    ),
    yes: bool = typer.Option(False, '--yes', help='Confirm a live run without prompting.'),
) -> None:
    """Preflight, render and build a template.

    Requires the release's Media to be downloaded and present in
    Proxmox ISO storage, plus a configured Linux bridge. ``--dry-run`` performs
    read-only Proxmox checks and renders the answer files under
    ``state/builds/<run-id>/``. A live run invokes Packer, recovers a sealed VM
    if Packer's shutdown cleanup disconnects, and verifies/converts the template.
    """
    try:
        loaded = load_settings()
        plan = plan_build(
            loaded.settings,
            release_id,
            profile,
            vmid,
            network_mode,
            build_ip,
            build_gateway,
            build_dns,
            update_passes=update_passes,
            redact_secrets=dry_run,
            replace=replace,
        )
    except PvepackError as error:
        _die(error)
        return

    table = Table(title=f'build plan: {plan.release.id} ({plan.profile})')
    table.add_column('check')
    table.add_column('status')
    table.add_column('detail')
    for check in plan.checks:
        colour = {'ok': 'green', 'warn': 'yellow', 'fail': 'red'}[check.status]
        table.add_row(check.name, f'[{colour}]{check.status}[/{colour}]', check.detail)
    console.print(table)

    path = write_plan(plan)
    if plan.failed:
        raise typer.Exit(3)

    console.print(f'vm id: {plan.vmid}   name: {plan.vm_name}')
    console.print(f'iso: {plan.iso_file}')
    console.print(f'run directory: {plan.run_dir}')
    for rendered in plan.rendered:
        console.print(f'  rendered {rendered.relative_to(plan.run_dir)}')
    console.print(f'plan: {path}')
    if dry_run:
        console.print('dry run: no var-file written and the rendered passwords are placeholders')
        return
    var_file = write_var_file(plan, loaded.settings)
    console.print(f'packer var-file: {var_file} (0600, contains the build password)')
    confirmed = yes or typer.confirm(
        f'Create VM {plan.vmid} and convert it to a template? This mutates Proxmox.',
        default=False,
    )
    if not confirmed:
        raise typer.Exit(1)
    console.print(f'starting packer build for VM {plan.vmid}; log: {plan.run_dir / "packer.log"}')

    # Packer prints the expected seal disconnect as "unknown error ... no route
    # to host" plus a "Build ... errored" summary. Those lines are kept in the
    # log file and only echoed when the run is not a recovered seal, so a normal
    # build no longer looks failed.
    deferred: list[str] = []

    def _packer_line(line: str) -> None:
        if not PROGRESS_ENABLED:
            return
        if 'aborted: skipping cleanup of step' in line:
            return
        lowered = line.lower()
        if 'error' in lowered or 'failed' in lowered or 'aborting' in lowered:
            deferred.append(line)
            return
        if '==>' in line:
            console.print(line, highlight=False)

    def _packer_event(message: str) -> None:
        console.print(f'[cyan]pvepack:[/cyan] {message}')

    packer_dir = repo_root() / 'packer' / 'linux' if plan.release.is_linux else None
    try:
        outcome = run_live_build(
            plan,
            loaded.settings,
            on_line=_packer_line,
            on_event=_packer_event,
            packer_dir=packer_dir,
        )
    except PvepackError as error:
        _flush_deferred(console, deferred)
        _die(error)
        return
    if not (outcome.seal_recovered and outcome.template_verified):
        _flush_deferred(console, deferred)
    console.print(f'packer log: {outcome.log_path}')
    if outcome.profile_report:
        _print_profile_summary(console, outcome.profile_report)
    if outcome.seal_recovered:
        console.print(
            '[yellow]note:[/yellow] packer exited non-zero because the guest shut down '
            'while Packer was still connected (expected post-seal disconnect); '
            'the sealed VM was recovered and converted.'
        )
    if outcome.template_verified:
        console.print(f'[green]template created:[/green] {outcome.template_detail}')
    else:
        console.print(f'[yellow]template not verified:[/yellow] {outcome.template_detail}')
        raise typer.Exit(3)


def _flush_deferred(console: Console, lines: list[str]) -> None:
    """Echo Packer error lines that were held back during the build."""
    for line in lines:
        console.print(line, highlight=False)


def _print_profile_summary(console: Console, report: dict[str, Any]) -> None:
    """Surface apply-lightweight-profile.ps1 results without opening the log."""
    summary = report.get('summary')
    if not isinstance(summary, dict):
        return
    console.print(
        f"profile: {report.get('profile', 'unknown')} - "
        f"{summary.get('successful', 0)} ok, {summary.get('skipped', 0)} skipped, "
        f"{summary.get('failed', 0)} failed"
    )
    actions = report.get('actions')
    if not isinstance(actions, list):
        return
    failed = [
        str(action.get('name'))
        for action in actions
        if isinstance(action, dict) and action.get('status') == 'failed'
    ]
    if failed:
        console.print(f'  failed actions: {", ".join(failed)} (details in the packer log)')


@app.command(rich_help_panel='Core')
def status(json_output: bool = typer.Option(False, '--json', help='Machine-readable output.')) -> None:
    """Show the deployment configuration and latest build state (local only)."""
    try:
        loaded = load_settings()
    except PvepackError as error:
        _die(error)
        return
    try:
        rows = collect_status(loaded.settings)
    except PvepackError as error:
        _die(error)
        return
    if json_output:
        console.print_json(json.dumps({row.field: row.value for row in rows}))
        return
    render_status(console, rows)


@app.command(rich_help_panel='Core')
def setup(
    env_file: Path | None = typer.Option(None, '--env-file', help='Non-interactive source file.'),
    target: Path | None = typer.Option(
        None, '--target', help='Where to write the config (default: ./.pvepack/pvepack.env).'
    ),
    check: bool = typer.Option(False, '--check', help='Validate without writing.'),
    force: bool = typer.Option(False, '--force', help='Overwrite an existing target.'),
    skip_pve_check: bool = typer.Option(False, '--skip-pve-check', help='Do not contact Proxmox.'),
) -> None:
    """Create or validate the deployment .env.

    [bold]Interactive[/bold]
      pvepack setup

    [bold]Non-interactive[/bold]
      pvepack setup --env-file config/pvepack.env.example

    Setup validates the Settings schema and, unless skipped, the Proxmox node and storages.
    It does not start a build.
    """
    try:
        path = run_setup(
            env_file=env_file,
            target=target,
            check=check,
            force=force,
            skip_pve_check=skip_pve_check,
        )
    except PvepackError as error:
        _die(error)
        return
    if path is not None and not check:
        console.print(f'configuration written to {path}')


@media_app.command('list', rich_help_panel='Inspect')
def media_list(json_output: bool = typer.Option(False, '--json', help='Machine-readable output.')) -> None:
    """List catalog Media and their inbox state."""
    try:
        loaded = load_settings()
        pins = load_media()
    except PvepackError as error:
        _die(error)
        return
    rows = []
    for pin in pins:
        complete = find_complete(loaded.settings, pin)
        partial = part_path(loaded.settings, pin)
        if complete is not None:
            state = 'present'
        elif partial.exists():
            state = f'partial:{partial.stat().st_size}'
        else:
            state = 'missing'
        rows.append(
            {
                'id': pin.id,
                'release': pin.release,
                'file_name': pin.file_name,
                'size': complete.stat().st_size if complete is not None else None,
                'evaluation_only': pin.evaluation_only,
                'state': state,
            }
        )
    if json_output:
        console.print_json(json.dumps(rows))
        return
    table = Table(title='Media')
    for column in ('id', 'release', 'size', 'eval', 'state'):
        table.add_column(column)
    for row in rows:
        table.add_row(
            str(row['id']),
            str(row['release']),
            format_size(row['size']) if isinstance(row['size'], int) else '-',
            str(row['evaluation_only']),
            str(row['state']),
        )
    console.print(table)


@media_app.command('scan', rich_help_panel='Inspect')
def media_scan(
    select: bool = typer.Option(False, '--select', help='Prompt for one ISO in the inbox.'),
    hash_files: bool = typer.Option(False, '--hash', help='Compute SHA-256 for each ISO.'),
    json_output: bool = typer.Option(False, '--json', help='Machine-readable output.'),
) -> None:
    """Scan ISO_INBOX, including partial .part files.

    Lists complete ISOs and incomplete .part downloads; --select prompts for one.
    """
    try:
        loaded = load_settings()
    except PvepackError as error:
        _die(error)
        return
    entries = scan_inbox(loaded.settings)
    rows = []
    for entry in entries:
        digest = sha256_file(entry.path) if hash_files and not entry.partial else None
        rows.append(
            {
                'name': entry.name,
                'size': entry.size,
                'partial': entry.partial,
                'sha256': digest,
            }
        )
    if json_output:
        console.print_json(json.dumps(rows))
        return
    if not entries:
        console.print(f'no ISO files in {loaded.settings.iso_inbox}')
        raise typer.Exit(3)
    table = Table(title=f'ISO inbox: {loaded.settings.iso_inbox}')
    for column in ('#', 'file', 'size', 'partial', 'sha256'):
        table.add_column(column)
    for index, row in enumerate(rows, start=1):
        table.add_row(
            str(index),
            str(row['name']),
            str(row['size']),
            str(row['partial']),
            str(row['sha256'] or ''),
        )
    console.print(table)
    if select:
        choice = typer.prompt('Select ISO number', type=int)
        if not 1 <= choice <= len(rows):
            raise typer.Exit(2)
        console.print(f'selected: {entries[choice - 1].path}')


def _asset_dest(settings: Settings, pin: SoftwarePin) -> Path:
    """ISOs belong in the PVE ISO store (ISO_INBOX); other assets stay local."""
    if pin.file_name.lower().endswith('.iso'):
        return settings.iso_inbox / pin.file_name
    return asset_path(pin)


def _download_asset(settings: Settings, component: str) -> None:
    try:
        pin = load_software(component)
    except PvepackError as error:
        _die(error)
        return
    target = _asset_dest(settings, pin)
    if target.is_file():
        try:
            verify_asset(pin, target)
        except PvepackError:
            pass
        else:
            console.print(f'asset already present: {target}')
            return
    console.print(f'downloading {pin.component} {pin.version}')
    progress = DownloadProgress(label='download', enabled=PROGRESS_ENABLED)
    try:
        path = download_asset(pin, target, progress=progress)
    except PvepackError as error:
        _die(error)
        return
    finally:
        progress.finish()
    console.print(f'asset ready: {path}')


@media_app.command('download', rich_help_panel='Download')
def media_download(
    media_id: str | None = typer.Argument(
        None, help='Media id from catalog/media.', autocompletion=_complete_media_ids
    ),
    asset: str | None = typer.Option(
        None, '--asset', help='Pinned build asset (virtio-win, cloudbase-init).',
        autocompletion=_complete_assets,
    ),
    yes: bool = typer.Option(False, '--yes', help='Use existing/resume without asking.'),
    no_resume: bool = typer.Option(False, '--no-resume', help='Restart a partial download.'),
) -> None:
    """Download/reuse official Media, or fetch a pinned build asset.

    MEDIA_ID downloads or reuses an ISO from the pinned official URL; the
    download host must match the pinned URL host, so cross-host redirects are
    refused. ``--asset COMPONENT`` fetches a catalog/software pin. ISO assets
    (virtio-win) go into the PVE ISO store (ISO_INBOX); the Cloudbase MSI stays
    in the local runtime assets directory. No upload step is needed — pvepack
    runs on the PVE node and reads that store directly.
    """
    if bool(media_id) == bool(asset):
        _die(ConfigError('pass MEDIA_ID or --asset (exactly one)'))
        return
    try:
        loaded = load_settings()
    except PvepackError as error:
        _die(error)
        return
    if asset:
        _download_asset(loaded.settings, asset)
        return
    assert media_id is not None
    try:
        pin = get_media(media_id)
    except PvepackError as error:
        _die(error)
        return
    existing = find_complete(loaded.settings, pin)
    if existing is not None:
        if not yes and not typer.confirm(f'Existing {existing.name} found. Use it?', default=True):
            raise typer.Exit(1)
        console.print(f'using existing {existing} ({existing.stat().st_size} bytes)')
        return
    partial = part_path(loaded.settings, pin)
    resume = loaded.settings.media_download_resume and not no_resume
    if partial.exists() and resume and not yes:
        resume = typer.confirm(
            f'Partial download found ({partial.stat().st_size} bytes). Resume?', default=True
        )
        if not resume:
            console.print('partial file kept; rerun with --no-resume to restart')
            raise typer.Exit(1)
    elif (
        partial.exists()
        and not resume
        and not yes
        and not typer.confirm('Resume is disabled. Discard the partial file and restart?', default=False)
    ):
        console.print('partial file kept; rerun with --yes to discard and restart')
        raise typer.Exit(1)
    console.print(f'downloading {pin.id}; Ctrl-C keeps the partial file')
    progress = DownloadProgress(label='download', enabled=PROGRESS_ENABLED)

    try:
        result = download_media(loaded.settings, pin, resume=resume, progress=progress)
    except KeyboardInterrupt:
        progress.finish()
        console.print('download cancelled; partial file kept for resume')
        raise typer.Exit(130) from None
    except PvepackError as error:
        progress.finish()
        _die(error)
        return
    progress.finish()
    console.print(f'downloaded {result.path} ({result.size} bytes)')


@media_app.command('verify', rich_help_panel='Inspect')
def media_verify(
    media_id: str = typer.Argument(..., help='Media id from catalog/media.', autocompletion=_complete_media_ids)
) -> None:
    """Check one Media file is present in the ISO inbox."""
    try:
        loaded = load_settings()
        pin = get_media(media_id)
        result = verify_existing(loaded.settings, pin)
    except PvepackError as error:
        _die(error)
        return
    if result is None:
        console.print(f'media not found: {pin.file_name}')
        raise typer.Exit(3)
    console.print(f'ok {result.path} ({result.size} bytes)')


@packer_app.command('validate', rich_help_panel='Validate')
def packer_validate(
    directory: Path | None = typer.Option(None, '--dir', help='Validate one HCL directory.'),
    var_file: Path | None = typer.Option(None, '--var-file', help='Validate-only var file.'),
    no_init: bool = typer.Option(False, '--no-init', help='Skip packer init.'),
) -> None:
    """Run packer init and validate the Windows, server and Linux HCL skeletons."""
    root = repo_root()
    packer_dir = root / 'packer'
    linux = packer_dir / 'linux'
    targets = (
        [(directory, var_file)]
        if directory is not None
        else [
            item
            for item in (
                (packer_dir, packer_dir / 'validate.pkrvars.hcl'),
                (packer_dir, packer_dir / 'validate-server.pkrvars.hcl')
                if (packer_dir / 'validate-server.pkrvars.hcl').is_file()
                else None,
                (linux, linux / 'validate.pkrvars.hcl') if linux.is_dir() else None,
            )
            if item is not None
        ]
    )
    for hcl_dir, hcl_vars in targets:
        try:
            result = validate_packer(hcl_dir, hcl_vars, init=not no_init)
        except PvepackError as error:
            _die(error)
            return
        console.print(f'{hcl_dir}: {result.stdout.strip() or "packer validate passed"}')
