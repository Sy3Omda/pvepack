"""Typed errors mapped to stable CLI exit codes."""


class PvepackError(Exception):
    exit_code = 2


class ConfigError(PvepackError):
    exit_code = 2


class PrereqError(PvepackError):
    exit_code = 3


class IsoTrustError(PvepackError):
    exit_code = 4


class BuildError(PvepackError):
    exit_code = 5


class PveApiError(PvepackError):
    exit_code = 7

    def __init__(self, message: str, status_code: int | None = None, path: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.path = path

