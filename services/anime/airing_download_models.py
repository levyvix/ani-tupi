"""Models, lock and formatting helpers for the airing download monitor."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from models.config import AiringDownloadsSettings, settings

__all__ = [
    "AiringDownloadSettings",
    "CycleLock",
    "CycleResult",
    "binding_for_source",
    "binding_headers",
    "now",
    "safe_error",
    "value",
]


class AiringDownloadSettings(AiringDownloadsSettings):
    """Runtime limits used by a single monitor cycle."""

    max_attempts: int = Field(default=3, ge=1, le=5)
    request_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    log_max_bytes: int = Field(default=512 * 1024, ge=4096)
    log_backup_count: int = Field(default=3, ge=1, le=10)

    @classmethod
    def from_application(cls, persisted: dict[str, Any] | None = None) -> AiringDownloadSettings:
        """Read application defaults and persisted monitor settings."""
        values: dict[str, Any] = {}
        app_value = getattr(settings, "airing_downloads", None)
        if app_value is not None:
            for name in cls.model_fields:
                if hasattr(app_value, name):
                    values[name] = getattr(app_value, name)
        values.update(persisted or {})

        return cls.model_validate(values)


@dataclass
class CycleResult:
    """Observable result of one scheduler invocation."""

    exit_code: int
    status: str
    started_at: str
    finished_at: str | None = None
    active: bool = False
    animes: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    total_releasing: int = 0
    caught_up: int = 0

    @property
    def already_downloaded(self) -> int:
        return sum(item.get("reason") == "already_downloaded" for item in self.animes)

    @property
    def pending(self) -> int:
        return sum(
            item.get("status") == "failed"
            or item.get("reason") == "source_not_configured"
            or bool(item.get("missing_episodes"))
            for item in self.animes
        )

    @property
    def successful(self) -> int:
        return sum(int(item.get("successful", 0)) for item in self.animes)

    @property
    def failed(self) -> int:
        return sum(int(item.get("failed", 0)) for item in self.animes)

    @property
    def skipped(self) -> int:
        return sum(int(item.get("skipped", 0)) for item in self.animes)

    def as_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "active": self.active,
            "successful": self.successful,
            "failed": self.failed,
            "skipped": self.skipped,
            "total_releasing": self.total_releasing,
            "caught_up": self.caught_up,
            "already_downloaded": self.already_downloaded,
            "pending": self.pending,
            "animes": self.animes,
            "error": self.error,
        }

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]


class _CycleLock:
    """Small advisory process lock with a readable owner marker."""

    def __init__(self, path: Path):
        self.path = path
        self._file = None

    def acquire(self) -> bool:
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._file.close()
            self._file = None
            return False
        self._file.seek(0)
        self._file.truncate()
        self._file.write(json.dumps({"pid": os.getpid(), "started_at": _now()}))
        self._file.flush()
        return True

    def release(self) -> None:
        if self._file is None:
            return
        import fcntl

        try:
            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _binding_headers(binding: Any) -> dict[str, str] | None:
    params = _value(binding, "params", {})
    headers = _value(params, "headers", {}) if isinstance(params, dict) else {}
    if not isinstance(headers, dict):
        return None
    return {str(key): str(value) for key, value in headers.items()}


def _binding_for_source(binding: Any, source: str) -> Any:
    """Return the saved context that belongs to one candidate source."""
    if _value(binding, "source") == source:
        return binding
    for alternative in _value(binding, "alternatives", []) or []:
        if _value(alternative, "source") == source:
            return alternative
    return binding


def _safe_error(exc: Exception) -> str:
    """Keep state/logs useful without allowing accidental token disclosure."""
    message = str(exc)
    for marker in ("Bearer ", "access_token=", "token="):
        if marker in message:
            message = message.split(marker, 1)[0] + marker + "[redacted]"
    return message[:500]


CycleLock = _CycleLock
now = _now
value = _value
binding_headers = _binding_headers
binding_for_source = _binding_for_source
safe_error = _safe_error
