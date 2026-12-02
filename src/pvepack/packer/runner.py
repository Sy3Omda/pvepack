"""Thin, testable wrapper around the Packer CLI."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from pvepack.errors import PrereqError

# The only Packer version this project validates and supports.
PACKER_VERSION = '1.16.2'
_VERSION = re.compile(r'v?(\d+\.\d+\.\d+)')


@dataclass
class PackerResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str


def find_packer() -> str | None:
    return shutil.which('packer')


def packer_version(binary: str | None = None) -> str | None:
    binary = binary or find_packer()
    if binary is None:
        return None
    result = subprocess.run([binary, 'version'], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    first = (result.stdout or result.stderr).strip().splitlines()
    return first[0] if first else None


def parse_packer_version(output: str | None) -> str | None:
    if not output:
        return None
    match = _VERSION.search(output)
    return match.group(1) if match else None


def run_packer(argv: list[str], cwd: Path, timeout: int = 600) -> PackerResult:
    binary = find_packer()
    if binary is None:
        raise PrereqError('packer is not installed on PATH')
    command = [binary, *argv]
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return PackerResult(command, result.returncode, result.stdout, result.stderr)


def ensure_plugins(hcl_dir: Path) -> None:
    """Run ``packer init`` so the pinned plugin set exists before a build."""
    hcl_dir = hcl_dir.resolve()
    if not hcl_dir.is_dir():
        raise PrereqError(f'Packer directory not found: {hcl_dir}')
    result = run_packer(['init', '.'], hcl_dir)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or 'unknown Packer error'
        raise PrereqError(f'packer init failed: {detail}')


def validate_packer(hcl_dir: Path, var_file: Path | None = None, init: bool = True) -> PackerResult:
    hcl_dir = hcl_dir.resolve()
    if not hcl_dir.is_dir():
        raise PrereqError(f'Packer directory not found: {hcl_dir}')
    if init:
        init_result = run_packer(['init', '.'], hcl_dir)
        if init_result.returncode != 0:
            raise PrereqError(init_result.stderr.strip() or 'packer init failed')
    argv = ['validate']
    if var_file is not None:
        if not var_file.is_file():
            raise PrereqError(f'Packer var file not found: {var_file}')
        argv.extend(['-var-file', str(var_file.resolve())])
    argv.append('.')
    result = run_packer(argv, hcl_dir)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or 'unknown Packer error'
        raise PrereqError(f'packer validate failed: {detail}')
    return result
