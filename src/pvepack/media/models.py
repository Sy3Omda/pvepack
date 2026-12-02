"""Media pin: the download record for one official ISO."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator


class MediaPin(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    release: str
    file_name: str
    url: str
    evaluation_only: bool = False

    @field_validator('url')
    @classmethod
    def _https(cls, value: str) -> str:
        if not value.startswith('https://'):
            raise ValueError('download URL must be HTTPS')
        return value

    @field_validator('file_name')
    @classmethod
    def _basename(cls, value: str) -> str:
        if not value or Path(value).name != value:
            raise ValueError('file_name must be a plain filename')
        if not value.lower().endswith('.iso'):
            raise ValueError('file_name must end with .iso')
        return value

