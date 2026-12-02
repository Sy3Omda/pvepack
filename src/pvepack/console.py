"""Interactive pvepack console (prompt_toolkit) over the existing CLI.

The console is a thin, additive front-end. It never contains build logic of its
own: commands are forwarded to ``python -m pvepack`` so the Typer CLI remains the
single source of truth for validation, confirmations and output. Completion is
catalog-aware and fuzzy; mutating commands are confirmed before dispatch.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from pvepack import __version__
from pvepack.catalog.loader import load_releases
from pvepack.config.loader import load_settings
from pvepack.config.models import Settings
from pvepack.errors import PvepackError
from pvepack.media.loader import load_media
from pvepack.status import collect_status, render_status

CONSOLE_COMMANDS: dict[str, str] = {
    'build': 'Preflight, render and build a Windows template',
    'clear': 'Clear the console',
    'console': 'You are already in the console',
    'doctor': 'Run the full read-only preflight',
    'exit': 'Leave the console',
    'help': 'Show console help (or help for one CLI command)',
    'list': 'List catalog releases',
    'media': 'Inspect, download or verify Media',
    'packer': 'Run Packer validation',
    'phases': 'Show the phased build runbook',
    'quit': 'Leave the console',
    'setup': 'Run the interactive setup wizard',
    'status': 'Show configuration and the latest build state',
    'version': 'Print the pvepack version',
}

MEDIA_SUBCOMMANDS = ('list', 'scan', 'download', 'verify')

MUTATING_PREFIXES = (
    'build',
    'media download',
)

_OPTIONS: dict[str, tuple[str, ...]] = {
    'build': (
        '--profile', '--dry-run', '--vmid', '--network-mode', '--build-ip',
        '--build-gateway', '--build-dns', '--update-passes', '--yes', '-h', '--help',
    ),
    'doctor': ('--offline', '--json', '-h', '--help'),
    'list': ('--json', '-h', '--help'),
    'setup': ('--env-file', '--target', '--check', '--force', '--skip-pve-check', '-h', '--help'),
    'media list': ('--json', '-h', '--help'),
    'media scan': ('--select', '--hash', '--json', '-h', '--help'),
    'media download': ('--asset', '--yes', '--no-resume', '-h', '--help'),
    'media verify': ('-h', '--help'),
    'packer validate': ('--dir', '--var-file', '--no-init', '-h', '--help'),
    'phases': (),
    'version': ('-h', '--help'),
    'help': (),
    'status': ('--json', '-h', '--help'),
    'clear': (),
    'exit': (),
    'quit': (),
}

_OPTION_VALUES: dict[str, tuple[str, ...]] = {
    '--network-mode': ('dhcp', 'ephemeral-static'),
    '--asset': ('virtio-win', 'cloudbase-init'),
}


def _selected_release(tokens: list[str]) -> str | None:
    """Return the release id typed after ``build``, if any."""
    if tokens and tokens[0] == 'build':
        for token in tokens[1:]:
            if not token.startswith('-'):
                return token
    return None


def _release_profiles(release_id: str | None) -> tuple[str, ...]:
    """Profiles allowed by the selected release (empty for Debian/Server)."""
    try:
        releases = list(load_releases())
    except Exception:  # noqa: BLE001 - completion must never crash the prompt
        return ()
    if release_id:
        for release in releases:
            if release.id == release_id:
                return tuple(release.profiles)
        return ()
    # No release typed yet: offer every profile the catalog knows.
    ordered: list[str] = []
    for release in releases:
        for profile in release.profiles:
            if profile not in ordered:
                ordered.append(profile)
    return tuple(ordered)


def _catalog_release_ids() -> tuple[str, ...]:
    try:
        return tuple(release.id for release in load_releases())
    except Exception:  # noqa: BLE001 - completion must never crash the prompt
        return ()


def _catalog_media_ids() -> tuple[str, ...]:
    try:
        return tuple(pin.id for pin in load_media())
    except Exception:  # noqa: BLE001
        return ()


def _catalog_release_names() -> dict[str, str]:
    try:
        return {release.id: release.display_name for release in load_releases()}
    except Exception:  # noqa: BLE001
        return {}


@lru_cache(maxsize=8)
def _command_options(key: str) -> tuple[str, ...]:
    return _OPTIONS.get(key, ('-h', '--help'))


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


class PvepackCompleter(Completer):
    """Catalog-aware completion for commands, subcommands, flags and values."""

    def get_completions(
        self, document: Document, complete_event: object
    ) -> Iterable[Completion]:
        text = document.text_before_cursor
        if text.lstrip() != text:
            text = text.lstrip()
        tokens = _split(text)
        current = '' if text.endswith(' ') else (tokens[-1] if tokens else '')
        index = len(tokens) if text.endswith(' ') else len(tokens) - 1
        start = -len(current)

        if index == 0:
            yield from self._commands(current, start)
            return
        if not tokens:
            return

        command = tokens[0]
        key = self._key(tokens)

        if command == 'help' and index >= 1:
            yield from self._commands(current, start)
            return
        if command == 'media' and index == 1:
            yield from self._match(MEDIA_SUBCOMMANDS, current, start, 'media command')
            return
        if command == 'packer' and index == 1:
            yield from self._match(('validate',), current, start, 'packer command')
            return

        previous = tokens[index - 1] if index > 0 else ''
        if previous == '--profile':
            yield from self._match(
                _release_profiles(_selected_release(tokens[:index])), current, start, 'profile'
            )
            return
        if previous in _OPTION_VALUES:
            yield from self._match(_OPTION_VALUES[previous], current, start, 'value')
            return

        if current.startswith('-'):
            yield from self._match(_command_options(key), current, start, 'option')
            return

        if command == 'build':
            if index == 1:
                yield from self._release_completions(current, start)
            else:
                yield from self._match(_command_options('build'), current, start, 'option')
            return
        if command == 'media':
            if index == 2 and tokens[1] in ('verify', 'download'):
                yield from self._match(_catalog_media_ids(), current, start, 'media')
            else:
                yield from self._match(_command_options(key), current, start, 'option')
            return
        yield from self._match(_command_options(key), current, start, 'option')

    def _release_completions(self, current: str, start: int) -> Iterable[Completion]:
        names = _catalog_release_names()
        lowered = current.lower()
        for candidate in _catalog_release_ids():
            if candidate.lower().startswith(lowered):
                yield Completion(
                    candidate,
                    start_position=start,
                    display_meta=names.get(candidate, 'release'),
                )

    @staticmethod
    def _key(tokens: list[str]) -> str:
        if tokens[0] == 'media' and len(tokens) >= 2 and tokens[1] in MEDIA_SUBCOMMANDS:
            return f'media {tokens[1]}'
        if tokens[0] == 'packer':
            return 'packer validate'
        return tokens[0]

    @staticmethod
    def _match(
        candidates: Iterable[str], current: str, start: int, meta: str
    ) -> Iterable[Completion]:
        lowered = current.lower()
        for candidate in candidates:
            if candidate.lower().startswith(lowered):
                yield Completion(candidate, start_position=start, display_meta=meta)

    def _commands(self, current: str, start: int) -> Iterable[Completion]:
        lowered = current.lower()
        for name, description in CONSOLE_COMMANDS.items():
            if name.startswith(lowered):
                yield Completion(name, start_position=start, display_meta=description)


def _console_settings() -> tuple[Settings | None, str]:
    try:
        return load_settings().settings, ''
    except PvepackError as error:
        return None, str(error)


def _print_banner(console: Console) -> None:
    settings, error = _console_settings()
    subtitle = 'complete · `help` lists commands · Ctrl-D exits'
    if settings is not None:
        detail = (
            f'node [bold]{settings.pve_node}[/bold] · '
            f'state {settings.state_dir}'
        )
    else:
        detail = 'no deployment configured; run `setup`'
    console.print(
        Panel.fit(
            f'[bold cyan]pvepack[/bold cyan] [green]{__version__}[/green]\n'
            f'[dim]{detail}[/dim]\n[dim]{subtitle}[/dim]',
            border_style='cyan',
            padding=(0, 1),
        )
    )


def _show_status(console: Console) -> None:
    settings, error = _console_settings()
    if settings is None:
        console.print(f'[yellow]no usable deployment:[/yellow] {error}')
        console.print('run [bold]setup[/bold] to create .env')
        return
    render_status(console, collect_status(settings))


def _help(console: Console, args: list[str]) -> None:
    if args:
        _forward([*args, '--help'])
        return
    table = Table(title='pvepack console commands')
    table.add_column('command', style='bold')
    table.add_column('description')
    for name, description in CONSOLE_COMMANDS.items():
        table.add_row(name, description)
    console.print(table)
    console.print(
        'Flags and positional values are completed with Tab. '
        'Use [bold]!<shell command>[/bold] for a shell command and '
        '[bold]!pvepack <args>[/bold] for the raw CLI.'
    )


def _reset_tty_cooked() -> None:
    """Hand a canonical (cooked) tty to a child command.

    prompt_toolkit normally restores the terminal after each prompt, but some
    terminals leave the line discipline in raw mode. In raw mode Enter arrives
    as ``^M`` and an interactive child (``setup``) never receives a newline.
    """
    if not sys.stdin.isatty():
        return
    try:
        import termios
    except ImportError:  # pragma: no cover - non-POSIX host
        return
    try:
        fd = sys.stdin.fileno()
        attrs = termios.tcgetattr(fd)
        attrs[3] |= termios.ICANON | termios.ECHO | termios.ISIG
        attrs[0] |= termios.ICRNL
        attrs[1] |= termios.OPOST
        termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
    except (termios.error, OSError, ValueError):
        pass


def _forward(argv: list[str]) -> int:
    _reset_tty_cooked()
    try:
        return subprocess.call([sys.executable, '-m', 'pvepack', *argv])
    finally:
        _reset_tty_cooked()


def _is_mutating(argv: list[str]) -> bool:
    if argv[:2] == ['build', '--dry-run'] or (argv and argv[0] == 'build' and '--dry-run' in argv):
        return False
    key = ' '.join(argv[:2])
    if key in MUTATING_PREFIXES:
        return True
    return bool(argv) and argv[0] in MUTATING_PREFIXES


def _missing_required(argv: list[str]) -> bool:
    """True when a mutating command is missing its required positional argument."""
    need = {'build': 1}.get(argv[0]) if argv else None
    if need is None:
        return False
    positional = [item for item in argv[1:] if not item.startswith('-')]
    return len(positional) < need


def _confirm(console: Console, session: PromptSession[str], argv: list[str]) -> bool:
    command = ' '.join(argv[:2])
    console.print(f'[yellow]mutating command:[/yellow] {command}')
    try:
        answer = session.prompt('  run it? [y/N] ', default='').strip().lower()
    except (KeyboardInterrupt, EOFError):
        return False
    return answer in {'y', 'yes'}


def _dispatch(console: Console, session: PromptSession[str], line: str) -> bool:
    """Return False when the console should exit."""
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith('!'):
        subprocess.call(stripped[1:], shell=True)
        return True
    tokens = _split(stripped)
    if not tokens:
        return True
    command, args = tokens[0], tokens[1:]
    if command in {'exit', 'quit'}:
        return False
    if command == 'clear':
        console.clear()
        return True
    if command == 'help':
        _help(console, args)
        return True
    if command == 'status':
        _show_status(console)
        return True
    if command == 'console':
        console.print('already inside the pvepack console; type [bold]help[/bold] for commands')
        return True
    if command == 'setup':
        _forward(['setup', *args])
        return True
    if command not in CONSOLE_COMMANDS:
        console.print(f'[red]unknown command:[/red] {command}; type [bold]help[/bold]')
        return True
    argv = [command, *args]
    if command in {'media', 'packer'} and len(argv) > 1:
        argv = [command, args[0], *args[1:]]
    if command in {'media', 'packer'} and not args:
        # Bare group name: show the group help instead of a "missing command" error.
        _forward([command, '--help'])
        return True
    if _is_mutating(argv) and '--yes' not in argv and '-y' not in argv:
        if _missing_required(argv):
            # Let the CLI print its own usage error; nothing is mutated.
            code = _forward(argv)
            if code:
                console.print(f'[red]command exited with {code}[/red]')
            return True
        if not _confirm(console, session, argv):
            return True
        argv.append('--yes')
    code = _forward(argv)
    if code:
        console.print(f'[red]command exited with {code}[/red]')
    return True


def should_launch_console() -> bool:
    """Open the console only for a real interactive terminal by default."""
    mode = os.environ.get('PVEPACK_CONSOLE', 'auto').lower()
    if mode == 'never' or os.environ.get('CI'):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    return mode in {'auto', 'always'}


def launch_console() -> None:
    """Run the interactive console until exit/Ctrl-D."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PvepackError('the console requires an interactive terminal')
    console = Console()
    _print_banner(console)
    history_dir = Path(
        os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local' / 'state'))
    ) / 'pvepack'
    history = history_dir / 'console_history'
    try:
        history_dir.mkdir(parents=True, exist_ok=True)
        history.touch(exist_ok=True)
        # `!` shell escapes can carry credentials; keep the history private.
        history.chmod(0o600)
    except OSError:
        history = Path.home() / '.pvepack_console_history'
    session: PromptSession[str] = PromptSession(
        history=FileHistory(str(history)),
        completer=PvepackCompleter(),
        auto_suggest=AutoSuggestFromHistory(),
        complete_while_typing=True,
        style=Style.from_dict(
            {
                'prompt': 'bold #ffb000',
                'bottom-toolbar': 'bg:#262626 #d0d0d0',
            }
        ),
        bottom_toolbar=HTML(
            ' pvepack · Tab complete · help · Ctrl-D exit '
        ),
    )
    while True:
        try:
            line = session.prompt(HTML('<prompt>pvepack</prompt> <b>❯</b> '))
        except KeyboardInterrupt:
            continue
        except EOFError:
            break
        if not _dispatch(console, session, line):
            break
    console.print('[dim]bye[/dim]')
