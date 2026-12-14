"""One-shot, non-interactive monitor for downloads of airing anime.

The monitor deliberately owns orchestration only.  Source selection and the
download implementation are injected (or discovered through the small set of
legacy interfaces used by this repository), which keeps a systemd invocation
independent from the interactive playback flow.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field
from tqdm import tqdm

from models.config import AiringDownloadsSettings, get_data_path, settings
from services.anilist.client import anilist_client
from services.anime.airing_downloads import AiringDownloadsService, is_caught_up, unwatched_range
from services.anime.airing_sources import EffectiveAiringSource
from services.anime.download_catalog import DownloadCatalog
from services.repository import rep
from utils.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "AiringDownloadScheduler",
    "AiringDownloadSettings",
    "CycleResult",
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


class AiringDownloadScheduler:
    """Run one bounded monitor cycle and persist its result."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        repository: Any | None = None,
        download_service: Any | None = None,
        binding_resolver: Callable[[int], Any] | Any | None = None,
        processor: Callable[[Any, Any], dict[str, Any]] | None = None,
        settings_obj: AiringDownloadSettings | None = None,
        state_path: Path | None = None,
        lock_path: Path | None = None,
        log_path: Path | None = None,
        show_progress: bool | None = None,
        ensure_sources: Callable[[], None] | None = None,
    ) -> None:
        self._init_lock = Lock()
        self._ensure_sources = ensure_sources
        self.client = client or anilist_client
        self.repository = repository or rep
        self.download_service = download_service
        if binding_resolver is None:
            try:
                from services.anime.airing_sources import AiringSourceStore

                binding_resolver = AiringSourceStore()
            except ImportError:
                pass
        self.binding_resolver = binding_resolver
        self.processor = processor
        self.show_progress = sys.stderr.isatty() if show_progress is None else show_progress
        self.settings = settings_obj or AiringDownloadSettings.from_application()
        data_path = get_data_path()
        self.state_path = state_path or data_path / "airing_download_state.json"
        self.lock_path = lock_path or data_path / "airing_download.lock"
        self.log_path = log_path or data_path / "airing_download.log"

    def run_once(self) -> CycleResult:
        started_at = _now()
        lock = _CycleLock(self.lock_path)
        if not lock.acquire():
            result = CycleResult(
                exit_code=0,
                status="active",
                started_at=started_at,
                finished_at=_now(),
                active=True,
                error="Outra execução do monitor já está ativa.",
            )
            try:
                self._append_log("cycle skipped: another run is active")
            except Exception as exc:
                logger.warning(
                    "Could not log skipped airing monitor cycle: %r",
                    exc,
                    exc_info=True,
                )
            return result

        try:
            result = self._run_locked(started_at)
            try:
                self._write_state(result)
            except Exception as exc:
                logger.exception(
                    "Failed to persist airing monitor cycle state to %s: %r",
                    self.state_path,
                    exc,
                )
                error = f"Falha ao persistir estado do ciclo: {_safe_error(exc)}"
                result = CycleResult(
                    exit_code=1,
                    status="failed",
                    started_at=result.started_at,
                    finished_at=_now(),
                    active=False,
                    animes=result.animes,
                    error=error,
                )
                try:
                    self._append_log(f"cycle state persistence failed: {_safe_error(exc)}")
                except Exception as log_exc:
                    logger.warning(
                        "Could not log airing monitor state persistence failure to %s: %r",
                        self.log_path,
                        log_exc,
                        exc_info=True,
                    )
            return result
        finally:
            lock.release()

    def status(self) -> dict[str, Any]:
        """Return the last persisted result without contacting AniList."""
        lock = _CycleLock(self.lock_path)
        if not lock.acquire():
            return {
                "status": "active",
                "active": True,
                "state_path": str(self.state_path),
            }
        lock.release()
        if not self.state_path.exists():
            return {"status": "unknown", "state_path": str(self.state_path)}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            data["state_path"] = str(self.state_path)
            return data
        except (OSError, json.JSONDecodeError):
            return {"status": "invalid", "state_path": str(self.state_path)}

    def _run_locked(self, started_at: str) -> CycleResult:
        try:
            if hasattr(self.client, "is_authenticated") and not self.client.is_authenticated():
                raise RuntimeError("Autenticação AniList não encontrada ou inválida.")
            now = time.time()
            entries = {}
            caught_up = total_releasing = 0
            seen = set()
            for entry in self._fetch_entries():
                media = _value(entry, "media", entry)
                anime_id = _value(media, "id")
                if not isinstance(anime_id, int) or anime_id <= 0 or anime_id in seen:
                    continue
                seen.add(anime_id)
                if self._is_releasing(media):
                    total_releasing += 1
                    if isinstance(entry, dict) and is_caught_up(entry, now=now):
                        caught_up += 1
                        continue
                entries[anime_id] = entry
        except Exception as exc:  # one cycle must terminate cleanly and observably
            error = _safe_error(exc)
            logger.exception(
                "Airing monitor cycle failed before anime processing: %s",
                error,
            )
            self._append_log(f"cycle failed before anime processing: {error}")
            return CycleResult(1, "failed", started_at, _now(), error=error)

        # The legacy adapter mutates the repository's selected anime.
        # The bound-source path uses independent episode pages and can overlap.
        parallel = self.processor is not None or hasattr(self.binding_resolver, "effective")
        workers = (
            min(self.settings.max_parallel_anime, settings.anime_download.max_parallel_downloads)
            if parallel
            else 1
        )
        with (
            tqdm(
                total=len(entries),
                desc="Animes",
                unit="anime",
                disable=not self.show_progress,
                position=0,
                bar_format="{desc} ᗧ{bar} {percentage:3.0f}% {n_fmt}/{total_fmt} [{elapsed}<{remaining}]",
            ) as progress,
            ThreadPoolExecutor(max_workers=workers) as pool,
        ):
            future_to_entry = {
                pool.submit(self._process_entry, anime_id, entry): (anime_id, entry)
                for anime_id, entry in entries.items()
            }
            futures = list(future_to_entry)
            records: dict[Any, dict[str, Any]] = {}
            for future in as_completed(futures):
                anime_id, entry = future_to_entry[future]
                try:
                    record = future.result()
                except Exception as exc:
                    logger.exception(
                        "Airing monitor worker raised unexpectedly for anime %s: %r",
                        anime_id,
                        exc,
                    )
                    error = _safe_error(exc)
                    record = {
                        "anilist_id": anime_id,
                        "title": str(_value(entry, "title", "Desconhecido")),
                        "status": "failed",
                        "reason": "processing_error",
                        "error": error,
                        "failed": 1,
                    }
                records[future] = record
                if record.get("error"):
                    self._append_log(f"anime {record['anilist_id']} failed: {record['error']}")
                progress.set_postfix_str(
                    f"{record['title'][:30]} · {record.get('status', 'em andamento')}",
                    refresh=False,
                )
                progress.update(1)
            # Keep status deterministic regardless of completion order.
            animes = [records[future] for future in futures]

        failed = any(item.get("status") == "failed" for item in animes)
        result = CycleResult(
            1 if failed else 0,
            "failed" if failed else "completed",
            started_at,
            _now(),
            animes=animes,
            total_releasing=total_releasing,
            caught_up=caught_up,
        )
        self._append_log(
            f"cycle completed: anime={len(animes)} successful={result.successful} "
            f"failed={result.failed} skipped={result.skipped}"
        )
        return result

    def _process_entry(self, anilist_id: int, entry: Any) -> dict[str, Any]:
        media = _value(entry, "media", entry)
        title = (
            _value(_value(media, "title", {}), "english")
            or _value(_value(media, "title", {}), "romaji")
            or _value(media, "title", "Desconhecido")
        )
        record: dict[str, Any] = {"anilist_id": anilist_id, "title": str(title)}
        try:
            if not self._is_releasing(media):
                return dict(record, status="skipped", reason="not_releasing", skipped=1)
            resolved = self._resolve_binding(anilist_id)
            binding = _value(resolved, "binding", resolved)
            if binding is None:
                return dict(record, status="skipped", reason="source_not_configured", skipped=1)
            record.update(
                source=_value(binding, "source"),
                source_origin=_value(resolved, "origin", "configured"),
            )
            record.update(self._process_anime(entry, binding, str(title)))
        except Exception as exc:
            logger.exception(
                "Airing monitor failed processing anime %s (%s): %s",
                anilist_id,
                title,
                _safe_error(exc),
            )
            record.update(
                status="failed", reason="processing_error", error=_safe_error(exc), failed=1
            )
        return record

    def _fetch_entries(self) -> list[Any]:
        result_method = getattr(self.client, "get_watching_releasing_entries", None)
        if result_method is not None:
            result = result_method()
            if hasattr(result, "ok"):
                if not result.ok:
                    raise RuntimeError(
                        getattr(result, "error", None) or "Falha ao consultar AniList."
                    )
                return list(getattr(result, "entries", []) or [])
            if isinstance(result, list):
                return result
        method = getattr(self.client, "get_airing_episodes_for_watching", None)
        if method is None:
            method = getattr(self.client, "get_watching_airing_for_monitor", None)
        if method is None:
            raise RuntimeError("Cliente AniList não oferece consulta de airing para o monitor.")
        entries = method()
        return list(entries or [])

    @staticmethod
    def _is_releasing(media: Any) -> bool:
        status = _value(media, "status")
        return str(status or "").upper() == "RELEASING"

    def _resolve_binding(self, anilist_id: int) -> Any | None:
        resolver = self.binding_resolver
        if resolver is None:
            return None
        if callable(resolver):
            return resolver(anilist_id)
        for method_name in ("effective", "effective_for", "get_effective", "get_binding"):
            method = getattr(resolver, method_name, None)
            if method:
                return method(anilist_id)
        if isinstance(resolver, dict):
            value = resolver.get(anilist_id)
            if isinstance(value, dict) and "configured" in value:
                if value.get("configured") is not None:
                    return {"binding": value["configured"], "origin": "configured"}
                if value.get("last_played") is not None:
                    return {"binding": value["last_played"], "origin": "last_played"}
                return None
            if value is not None and hasattr(value, "configured"):
                configured = getattr(value, "configured", None)
                if configured is not None:
                    return {"binding": configured, "origin": "configured"}
                last_played = getattr(value, "last_played", None)
                if last_played is not None:
                    return {"binding": last_played, "origin": "last_played"}
            return value
        if hasattr(resolver, "configured"):
            configured = getattr(resolver, "configured", None)
            if configured is not None:
                return {"binding": configured, "origin": "configured"}
            last_played = getattr(resolver, "last_played", None)
            if last_played is not None:
                return {"binding": last_played, "origin": "last_played"}
        return None

    def _process_anime(self, entry: Any, binding: Any, title: str) -> dict[str, Any]:
        if self.processor is not None:
            return dict(self.processor(entry, binding))
        with self._init_lock:
            if self.download_service is None:
                from services.anime.download_service import AnimeDownloadService

                self.download_service = AnimeDownloadService()

        if hasattr(self.binding_resolver, "effective"):
            return self._process_bound_anime(entry, binding)

        self._load_sources()
        # This is a conservative adapter for the current repository contract.
        # Newer download services can replace it by accepting ``processor``.
        source = _value(binding, "source")
        if not source or "," in str(source) or str(source).lower() == "mixed":
            return {"status": "skipped", "reason": "ambiguous_source"}
        if (
            hasattr(self.repository, "get_active_sources")
            and source not in self.repository.get_active_sources()
        ):
            return {"status": "failed", "reason": "source_unavailable", "failed": 1}

        self.repository.clear_search_results()
        self.repository.add_anime(
            _value(binding, "title", title),
            _value(binding, "anime_url", ""),
            source,
            _value(binding, "params", {}) or {},
        )
        self.repository.search_episodes(_value(binding, "title", title), source_filter=source)
        params = _value(binding, "params", {}) or {}
        season = params.get("season", 1) if isinstance(params, dict) else 1
        episode_numbers = self.repository.get_episode_list(_value(binding, "title", title), season)
        progress = int(_value(entry, "progress", 0) or 0)
        next_airing = _value(_value(entry, "media", entry), "nextAiringEpisode")
        next_episode = _value(next_airing, "episode") if next_airing else None
        candidates = [number for number in episode_numbers if number > progress]
        if next_episode:
            candidates = [number for number in candidates if number < int(next_episode)]
        if not candidates:
            return {"status": "skipped", "reason": "no_available_episodes", "skipped": 1}

        successful = failed = skipped = 0
        for episode_number in sorted(set(candidates)):
            episode_done = False
            for _attempt in range(self.settings.max_attempts):
                page = self.repository.get_episode_url_and_source(
                    _value(binding, "title", title), episode_number
                )
                if not page or page[1] != source:
                    break
                player_urls = self._resolve_player_urls(page[0], source)
                for player_url in player_urls:
                    result = self.download_service.download_episodes(
                        anime_title=_value(binding, "title", title),
                        range_input=str(episode_number),
                        total_episodes=max(episode_number, 1),
                        get_episode_url=lambda _number, url=player_url: (url, source),
                        headers=_binding_headers(binding),
                        referrer=page[0],
                        max_attempts=1,
                        request_timeout_seconds=self.settings.request_timeout_seconds,
                    )
                    attempt_successful = int(_value(result, "successful", 0) or 0)
                    attempt_skipped = len(_value(result, "skipped", []) or [])
                    if attempt_successful or attempt_skipped:
                        successful += attempt_successful
                        skipped += attempt_skipped
                        episode_done = True
                        break
                if episode_done:
                    break
            if not episode_done:
                failed += 1
        return {
            "status": "failed" if failed else "completed",
            "successful": successful,
            "failed": failed,
            "skipped": skipped,
            "reason": "download_failed" if failed else "downloaded_or_current",
        }

    def _load_sources(self) -> None:
        with self._init_lock:
            if self._ensure_sources is not None:
                self._ensure_sources()
                self._ensure_sources = None

    def _local_episodes(self, anilist_id: int, binding: Any) -> frozenset[int]:
        if not settings.anime_download.skip_already_downloaded or not hasattr(
            self.download_service, "db_path"
        ):
            return frozenset()
        catalog = DownloadCatalog(self.download_service.db_path, self.download_service.download_dir)
        season = binding.params.get("season", 1)
        return frozenset(
            ep.episode_number
            for ep in catalog.list_episodes(anilist_id, season=season, variant=binding.variant)
        )

    def _process_bound_anime(self, entry: dict, binding: Any) -> dict[str, Any]:
        anilist_id = entry["media"]["id"]
        local = self._local_episodes(anilist_id, binding)
        backlog = unwatched_range(entry, now=time.time())
        if backlog is not None and all(number in local for number in backlog):
            return {"status": "skipped", "reason": "already_downloaded", "skipped": len(backlog)}

        self._load_sources()
        selector = AiringDownloadsService(
            client=self.client, repository=self.repository, source_store=self.binding_resolver
        )
        with ThreadPoolExecutor(max_workers=self.settings.max_parallel_sources) as executor:
            selection = selector.select_for_entry(
                entry,
                source=EffectiveAiringSource(binding, "binding"),
                local=local,
                executor=executor,
            )
        missing = sum(
            number not in local and number not in selection.candidates_by_episode
            for number in backlog or ()
        )
        if not selection.episodes:
            return {
                "status": "skipped",
                "reason": "no_available_episodes",
                "skipped": 1,
                "missing_episodes": missing,
            }

        selected_binding = selection.source.binding
        successful = failed = skipped = 0
        for candidates in selection.candidates_by_episode.values():
            for source_candidate, player_url in self._player_attempts(candidates):
                candidate_binding = _binding_for_source(selected_binding, source_candidate.source)
                result = self.download_service.download_episodes(
                    anime_title=_value(candidate_binding, "title", selected_binding.title),
                    range_input=str(source_candidate.source_episode_number),
                    total_episodes=source_candidate.source_episode_number,
                    get_episode_url=lambda _n, u=player_url, s=source_candidate.source: (
                        u,
                        s,
                    ),
                    anilist_id=anilist_id,
                    season=source_candidate.season,
                    catalog_episode_number=source_candidate.episode_number,
                    source=source_candidate.source,
                    variant=_value(candidate_binding, "variant", selected_binding.variant),
                    silent=not self.show_progress,
                    strict=True,
                    headers=_binding_headers(candidate_binding),
                    # Playback passes the episode page as referrer
                    # for every extracted player candidate.
                    referrer=source_candidate.url,
                    max_attempts=1,
                    request_timeout_seconds=self.settings.request_timeout_seconds,
                    progress_position=None if self.show_progress else 0,
                )
                attempt_successful = int(_value(result, "successful", 0) or 0)
                attempt_skipped = len(_value(result, "skipped", []) or [])
                if attempt_successful or attempt_skipped:
                    successful += attempt_successful
                    skipped += attempt_skipped
                    break
            else:
                failed += 1
        return {
            "status": "failed" if failed else "completed",
            "successful": successful,
            "failed": failed,
            "skipped": skipped,
            "missing_episodes": missing,
            "reason": "download_failed" if failed else "downloaded_or_current",
        }

    def _player_attempts(self, candidates: tuple) -> Iterator[tuple[Any, str]]:
        """Resolve each source just before its first attempt, preserving rank order."""
        for _attempt in range(self.settings.max_attempts):
            alternatives = []
            for candidate in candidates:
                urls = self._resolve_player_urls(candidate.url, candidate.source)
                if urls:
                    yield candidate, urls[0]
                    alternatives.append((candidate, urls[1:]))
            for rank in range(max((len(urls) for _, urls in alternatives), default=0)):
                for candidate, urls in alternatives:
                    if rank < len(urls):
                        yield candidate, urls[rank]

    def _resolve_player_urls(self, page_url: str, source: str) -> list[str]:
        method = getattr(self.repository, "search_player_from_page", None)
        if method is None:
            return []
        candidates = method(page_url, source) or []
        return list(dict.fromkeys(url for url in candidates if isinstance(url, str) and url))

    def _write_state(self, result: CycleResult) -> None:
        payload = result.as_dict()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_path = tempfile.mkstemp(
            prefix=f".{self.state_path.name}.", dir=self.state_path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(raw_path, 0o600)
            os.replace(raw_path, self.state_path)
        finally:
            if os.path.exists(raw_path):
                os.unlink(raw_path)

    def _append_log(self, message: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = f"{_now()} {message}\n"
        if (
            self.log_path.exists()
            and self.log_path.stat().st_size + len(line.encode()) > self.settings.log_max_bytes
        ):
            for index in range(self.settings.log_backup_count, 0, -1):
                old = self.log_path.with_name(f"{self.log_path.name}.{index}")
                newer = self.log_path.with_name(f"{self.log_path.name}.{index + 1}")
                if old.exists():
                    if index == self.settings.log_backup_count:
                        old.unlink()
                    else:
                        old.replace(newer)
            self.log_path.replace(self.log_path.with_name(f"{self.log_path.name}.1"))
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        os.chmod(self.log_path, 0o600)


def _safe_error(exc: Exception) -> str:
    """Keep state/logs useful without allowing accidental token disclosure."""
    message = str(exc)
    for marker in ("Bearer ", "access_token=", "token="):
        if marker in message:
            message = message.split(marker, 1)[0] + marker + "[redacted]"
    return message[:500]
