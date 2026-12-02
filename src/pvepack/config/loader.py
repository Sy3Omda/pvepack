"""Load one .env file plus process overrides into Settings."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values
from pydantic import ValidationError

from pvepack.config.models import (
    ENV_MAP,
    ENV_ORDER,
    SECRET_FIELDS,
    Settings,
    is_placeholder,
    placeholder_fields,
)
from pvepack.errors import ConfigError
from pvepack.paths import runtime_home

ENV_FILE_VARIABLE = 'PVEPACK_ENV_FILE'
SYSTEM_ENV_FILE = Path('/etc/pvepack/pvepack.env')


def runtime_env_file(environ: dict[str, str] | None = None) -> Path:
    environ = environ or dict(os.environ)
    home = Path(environ.get('PVEPACK_HOME') or runtime_home()).expanduser()
    return home / 'pvepack.env'


@dataclass
class LoadedSettings:
    settings: Settings
    env_file: Path | None
    warnings: list[str] = field(default_factory=list)


def resolve_env_file(explicit: Path | None = None, environ: dict[str, str] | None = None) -> Path | None:
    environ = environ or dict(os.environ)
    if explicit is not None:
        return explicit.expanduser()
    if env_path := environ.get(ENV_FILE_VARIABLE):
        return Path(env_path).expanduser()
    cwd_file = Path.cwd() / '.env'
    if cwd_file.exists():
        return cwd_file
    runtime_file = runtime_env_file(environ)
    if runtime_file.exists():
        return runtime_file
    if SYSTEM_ENV_FILE.exists():
        return SYSTEM_ENV_FILE
    return None


def read_env_values(path: Path) -> dict[str, str]:
    """Return only known env names and values, for wizard defaults."""
    if not path.exists():
        return {}
    values = dotenv_values(path)
    return {
        env_name: str(value)
        for env_name, value in values.items()
        if env_name in ENV_MAP and value is not None
    }


def _read_env_file(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    if not path.is_file():
        raise ConfigError(f'environment path is not a file: {path}')
    values = dotenv_values(path)
    mapped: dict[str, object] = {}
    for env_name, raw in values.items():
        if env_name not in ENV_MAP or raw is None:
            continue
        mapped[ENV_MAP[env_name]] = raw
    return mapped


def _check_permissions(path: Path) -> None:
    if os.name == 'nt':
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ConfigError(f'{path} must be mode 0600 (found {oct(mode)}); run: chmod 600 {path}')


def _holds_secret_payload(raw: dict[str, object]) -> bool:
    """True when the file carries a real secret, so it must stay private.

    A template file (the shipped example, a validate fixture) only holds
    placeholders; enforcing 0600 and the Git check on it would block the
    documented ``setup --env-file`` flow without protecting anything.
    """
    for field_name in SECRET_FIELDS:
        value = raw.get(field_name)
        if value is None:
            continue
        text = str(value).strip()
        if text and not is_placeholder(value):
            return True
    return False


def _is_git_tracked(path: Path) -> bool:
    try:
        result = subprocess.run(
            ['git', '-C', str(path.parent), 'ls-files', '--error-unmatch', '--', path.name],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def _format_validation_error(error: ValidationError) -> str:
    lines: list[str] = []
    for item in error.errors(include_input=False):
        location = '.'.join(str(part) for part in item['loc'])
        lines.append(f'{location}: {item["msg"]}')
    return '; '.join(lines)


def load_settings(
    explicit_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> LoadedSettings:
    environ = dict(os.environ) if environ is None else dict(environ)
    path = resolve_env_file(explicit_path, environ)
    warnings: list[str] = []
    raw: dict[str, object] = {}
    if path is not None and path.exists():
        file_values = _read_env_file(path)
        if _holds_secret_payload(file_values):
            _check_permissions(path)
            if _is_git_tracked(path):
                raise ConfigError(f'{path} is tracked by Git; secrets must not be committed')
        raw.update(file_values)
    elif path is not None and explicit_path is not None:
        raise ConfigError(f'environment file not found: {path}')

    for env_name, field_name in ENV_MAP.items():
        if env_name in environ and environ[env_name] != '':
            raw[field_name] = environ[env_name]

    if not raw:
        raise ConfigError('no pvepack configuration found; run: pvepack setup')

    try:
        settings = Settings.model_validate(raw)
    except ValidationError as error:
        raise ConfigError(_format_validation_error(error)) from error

    placeholders = [env for env, field in ENV_MAP.items() if field in set(placeholder_fields(settings))]
    if placeholders:
        warnings.append(
            f'placeholders still set: {", ".join(placeholders)}; fill them before a real build'
        )

    return LoadedSettings(settings=settings, env_file=path, warnings=warnings)


def _value_for_env(settings: Settings, field_name: str) -> str:
    value = getattr(settings, field_name)
    if value is None:
        return ''
    if hasattr(value, 'get_secret_value'):
        return value.get_secret_value()  # type: ignore[no-any-return]
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple):
        return f'{value[0]}-{value[1]}'
    return str(value)


def render_env(settings: Settings) -> str:
    lines = [
        '# pvepack deployment configuration.',
        '# Generated by pvepack setup. Mode 0600; never commit this file.',
        '',
    ]
    for env_name in ENV_ORDER:
        field_name = ENV_MAP[env_name]
        lines.append(f'{env_name}={_value_for_env(settings, field_name)}')
    return '\n'.join(lines) + '\n'


def write_env_file(path: Path, settings: Settings, force: bool = False) -> None:
    path = path.expanduser()
    if path.exists() and not force:
        raise ConfigError(f'{path} already exists; use --force to overwrite')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.pvepack-', suffix='.env', dir=path.parent)
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(render_env(settings))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink()
