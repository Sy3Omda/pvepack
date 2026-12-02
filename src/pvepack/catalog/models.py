"""Release catalog schema. Media pins live separately."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal['customized', 'installation_only']


class Firmware(BaseModel):
    model_config = ConfigDict(extra='forbid')
    bios: Literal['ovmf', 'seabios'] = 'ovmf'
    efi: bool = True
    secure_boot: bool = False


class Tpm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = False
    version: str = 'v2.0'


class Hardware(BaseModel):
    model_config = ConfigDict(extra='forbid')
    pve_os: str
    memory_mb: int = Field(ge=1024)
    cores: int = Field(default=2, ge=1, le=64)
    disk_gb: int = Field(ge=20)
    image_index: int = Field(default=1, ge=1)
    firmware: Firmware = Field(default_factory=Firmware)
    tpm: Tpm = Field(default_factory=Tpm)
    machine: str = 'q35'
    cpu_type: str = 'x86-64-v2-AES'


class Release(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    display_name: str
    short_name: str | None = None
    family: str
    edition: str
    mode: Mode = 'customized'
    media: list[str] = Field(default_factory=list)
    profiles: list[str] = Field(default_factory=list)
    hardware: Hardware

    @property
    def is_installation_only(self) -> bool:
        return self.mode == 'installation_only'

    @property
    def is_linux(self) -> bool:
        return self.family in {'debian'}
