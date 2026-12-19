"""Selection of safe airing episodes for a single monitor cycle.

This module intentionally stops at source selection and episode selection. It
does not download or update AniList progress.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import Any

from models.download import AiringEpisodeCandidate, AiringSourceBinding
from services.anilist.client import AiringWatchQueryResult, anilist_client
from services.anime.airing_grace import is_monitor_eligible
from services.anime.airing_sources import EffectiveAiringSource, get_effective_source
from services.anime.source_contexts import (
    binding_from_source_candidates,
    source_candidates_for,
)
from services.repository import rep
from utils.logging import get_logger
from utils.title_normalization import normalize_title_for_dedup

__all__ = [
    "AiringDownloadSelectionError",
    "AiringMonitorQueryError",
    "AiringDownloadsService",
    "AiringEpisodeSelector",
    "filter_current_releasing",
    "is_caught_up",
    "unwatched_range",
    "select_published_episodes",
]


logger = get_logger(__name__)
_NUMBER_RE = re.compile(r"\d+")
_SPECIAL_WORDS = re.compile(r"\b(?:special|ova|ona|movie|recap|extra)\b", re.IGNORECASE)


class AiringMonitorQueryError(RuntimeError):
    """The current AniList list could not be obtained."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class AiringDownloadSelectionError(RuntimeError):
    """The linked source cannot provide an unambiguous episode list."""


@dataclass(frozen=True)
class AiringSelection:
    """Source context and the selected published episodes for one anime."""

    source: EffectiveAiringSource
    episodes: tuple[AiringEpisodeCandidate, ...]
    candidates_by_episode: dict[int, tuple[AiringEpisodeCandidate, ...]] = field(
        default_factory=dict
    )


def filter_current_releasing(entries: list[dict]) -> list[dict]:
    """Filter and deduplicate raw Watching entries defensively.

    Includes releasing anime plus finished anime still within the grace period.
    """
    result: list[dict] = []
    seen_ids: set[int] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        list_status = entry.get("status")
        media = entry.get("media")
        if list_status is not None and list_status != "CURRENT":
            continue
        if not isinstance(media, dict) or not is_monitor_eligible(media):
            continue
        media_id = media.get("id")
        if not isinstance(media_id, int) or media_id <= 0 or media_id in seen_ids:
            continue
        seen_ids.add(media_id)
        result.append(entry)
    return result


def _batch_values(batch: Any) -> tuple[list[str], list[str], str, int | None]:
    """Read the plugin episode contract without positional-number fallback."""
    titles = getattr(batch, "titles", None)
    urls = getattr(batch, "urls", None)
    source = getattr(batch, "source", None)
    season = getattr(batch, "season", None)
    if isinstance(batch, dict):
        titles = batch.get("titles")
        urls = batch.get("urls")
        source = batch.get("source")
        season = batch.get("season", 1)
    if not isinstance(titles, list) or not isinstance(urls, list) or not isinstance(source, str):
        raise AiringDownloadSelectionError("source returned an invalid episode batch")
    if len(titles) != len(urls):
        raise AiringDownloadSelectionError("source returned unaligned episode titles and URLs")
    return titles, urls, source, season


def _episode_number(title: str) -> int | None:
    if not isinstance(title, str) or _SPECIAL_WORDS.search(title):
        return None
    numbers = _NUMBER_RE.findall(title)
    if not numbers:
        return None
    number = int(numbers[-1])
    return number if number > 0 else None


def _published_cutoff(media: dict, now: float) -> int | None:
    next_airing = media.get("nextAiringEpisode")
    if isinstance(next_airing, dict):
        episode = next_airing.get("episode")
        airing_at = next_airing.get("airingAt")
        if (
            isinstance(episode, int)
            and episode >= 1
            and isinstance(airing_at, (int, float))
            and airing_at > now
        ):
            return episode

    if is_monitor_eligible(media, now=now) and str(media.get("status") or "").upper() == "FINISHED":
        total_episodes = media.get("episodes")
        if (
            isinstance(total_episodes, int)
            and not isinstance(total_episodes, bool)
            and total_episodes > 0
        ):
            return total_episodes + 1
    return None


def unwatched_range(entry: dict, *, now: float) -> range | None:
    """Return the AniList backlog, or None when no trustworthy cutoff exists."""
    media = entry.get("media")
    progress = entry.get("progress")
    if not isinstance(media, dict) or not isinstance(progress, int) or progress < 0:
        return None
    cutoff = _published_cutoff(media, now)
    return range(progress + 1, cutoff) if cutoff is not None else None


def is_caught_up(entry: dict, *, now: float) -> bool:
    """Skip source lookup only when the schedule rules out unseen episodes."""
    backlog = unwatched_range(entry, now=now)
    return backlog is not None and not backlog


def select_published_episodes(
    entry: dict,
    binding: AiringSourceBinding,
    batches: list[Any],
    *,
    now: float | None = None,
) -> list[AiringEpisodeCandidate]:
    """Select only real, numbered episodes above AniList progress.

    A source list is treated as a set of explicit episode labels. Missing
    numbers remain missing; no positional fallback or range expansion is used.
    """
    media = entry.get("media")
    effective_now = time.time() if now is None else now
    if not isinstance(media, dict) or not is_monitor_eligible(media, now=effective_now):
        return []

    progress = entry.get("progress", 0)
    progress = progress if isinstance(progress, int) and progress >= 0 else 0
    cutoff = _published_cutoff(media, effective_now)
    candidates: dict[int, AiringEpisodeCandidate] = {}
    ambiguous: set[int] = set()

    for batch in batches or []:
        titles, urls, source, season = _batch_values(batch)
        if source != binding.source:
            raise AiringDownloadSelectionError(
                f"linked source returned data labelled as {source!r}"
            )
        for title, url in zip(titles, urls):
            source_number = _episode_number(title)
            if source_number is None or not isinstance(url, str):
                continue
            episode_number = binding.anilist_episode_number(source_number)
            if episode_number <= progress or (cutoff is not None and episode_number >= cutoff):
                continue
            try:
                candidate = AiringEpisodeCandidate(
                    episode_number=episode_number,
                    source_episode_number=source_number,
                    title=title,
                    url=url,
                    source=source,
                    season=season,
                )
            except ValueError:
                continue
            previous = candidates.get(episode_number)
            if previous is not None and previous.url != candidate.url:
                ambiguous.add(episode_number)
            else:
                candidates.setdefault(episode_number, candidate)

    return [candidates[number] for number in sorted(candidates) if number not in ambiguous]


class AiringDownloadsService:
    """Coordinate the monitor's read-only AniList and source selection."""

    def __init__(self, client=None, repository=None, source_store=None) -> None:
        self.client = client or anilist_client
        self.repository = repository or rep
        self.source_store = source_store

    def query_watching(self) -> AiringWatchQueryResult:
        """Return current releasing entries, retaining authentication/API errors."""
        result = self.client.get_watching_releasing_entries()
        if not isinstance(result, AiringWatchQueryResult):
            # Keep the service usable with a narrow legacy test double while
            # still making a successful empty list explicit.
            entries = result if isinstance(result, list) else []
            return AiringWatchQueryResult(filter_current_releasing(entries))
        if not result.ok:
            return result
        return AiringWatchQueryResult(filter_current_releasing(result.entries))

    def get_watching_releasing(self) -> list[dict]:
        """Return entries or raise a typed error; an empty list is successful."""
        result = self.query_watching()
        if not result.ok:
            raise AiringMonitorQueryError(
                result.error_kind or "api", result.error or "query failed"
            )
        return result.entries

    def effective_source(self, anilist_id: int) -> EffectiveAiringSource:
        if hasattr(self.source_store, "effective"):
            return self.source_store.effective(anilist_id)
        return get_effective_source(anilist_id, self.source_store)

    def _refresh_source_binding(
        self, anilist_id: int, binding: AiringSourceBinding
    ) -> AiringSourceBinding:
        """Recover missing or stale source pages using a title search."""
        search_anime = getattr(self.repository, "search_anime", None)
        if not callable(search_anime):
            return binding

        try:
            search_results = search_anime(binding.title, verbose=False)
        except Exception as exc:
            logger.warning(
                "Busca de fontes indisponível para %s: %r",
                binding.title,
                exc,
                exc_info=True,
            )
            return binding

        repository_title = next(
            (
                result.title
                for result in getattr(search_results, "results", ())
                if isinstance(getattr(result, "title", None), str)
                and normalize_title_for_dedup(result.title)
                == normalize_title_for_dedup(binding.title)
            ),
            None,
        )
        if repository_title is None:
            return binding

        candidates = source_candidates_for(
            self.repository, repository_title, search_results=search_results
        )
        if len(candidates) < 1 + len(binding.alternatives):
            return binding
        refreshed = binding_from_source_candidates(
            binding.title,
            candidates,
            preferred_source=binding.source,
        )
        if refreshed is None:
            return binding

        refreshed = refreshed.model_copy(
            update={
                "episode_number": binding.episode_number,
                "episode_number_offset": binding.episode_number_offset,
                "episode_mapping": binding.episode_mapping,
                "recorded_at": binding.recorded_at,
            }
        )
        if refreshed == binding:
            return binding

        save_binding = getattr(self.source_store, "save_binding", None)
        if callable(save_binding):
            try:
                save_binding(anilist_id, refreshed)
            except Exception as exc:
                logger.warning(
                    "Não foi possível atualizar fontes de %s: %r",
                    binding.title,
                    exc,
                    exc_info=True,
                )
        return refreshed

    def fetch_source_episodes(self, binding: AiringSourceBinding) -> list[Any]:
        """Refresh episodes from exactly the linked plugin and saved page."""
        sources = getattr(self.repository, "sources", {})
        plugin = sources.get(binding.source) if isinstance(sources, dict) else None
        if plugin is None:
            raise AiringDownloadSelectionError(f"source {binding.source!r} is unavailable")
        try:
            batches = plugin.search_episodes(binding.title, binding.anime_url, binding.params)
        except Exception as exc:
            logger.warning(
                "Source %r failed to list episodes for %r: %r",
                binding.source,
                binding.title,
                exc,
                exc_info=True,
            )
            raise AiringDownloadSelectionError(
                f"source {binding.source!r} failed to list episodes: {exc}"
            ) from exc
        return list(batches or [])

    @staticmethod
    def _source_bindings(binding: AiringSourceBinding) -> list[AiringSourceBinding]:
        """Expand one aggregate binding into its ordered source contexts."""
        primary = binding.model_copy(update={"alternatives": []})
        bindings = [primary]
        for alternative in binding.alternatives:
            bindings.append(
                binding.model_copy(
                    update={
                        "title": alternative.title,
                        "source": alternative.source,
                        "anime_url": alternative.anime_url,
                        "params": alternative.params,
                        "variant": alternative.variant,
                        "alternatives": [],
                    }
                )
            )
        return bindings

    def _list_candidates(
        self, entry: dict, binding: AiringSourceBinding
    ) -> list[AiringEpisodeCandidate] | AiringDownloadSelectionError:
        try:
            return select_published_episodes(entry, binding, self.fetch_source_episodes(binding))
        except AiringDownloadSelectionError as exc:
            return exc

    def select_for_entry(
        self,
        entry: dict,
        *,
        source: EffectiveAiringSource | None = None,
        local: frozenset[int] = frozenset(),
        executor: Executor | None = None,
    ) -> AiringSelection:
        """List saved pages first, rediscovering sources only for missing episodes."""
        media = entry.get("media") if isinstance(entry, dict) else None
        anilist_id = media.get("id") if isinstance(media, dict) else None
        if not isinstance(anilist_id, int) or anilist_id <= 0:
            raise AiringDownloadSelectionError("Watching entry has no valid AniList ID")
        source = source or self.effective_source(anilist_id)
        if source.binding is None:
            raise AiringDownloadSelectionError(source.reason or "no usable source binding")

        bindings = self._source_bindings(source.binding)

        def lookup(binding: AiringSourceBinding):
            return self._list_candidates(entry, binding)

        # Executor.map returns results in saved priority order even if the
        # secondary source finishes first. Reuse unchanged pages after refresh.
        run = executor.map if executor else map
        results = list(run(lookup, bindings))
        listed = {ep.episode_number for batch in results if isinstance(batch, list) for ep in batch}
        backlog = unwatched_range(entry, now=time.time())
        if not listed or any(n not in local and n not in listed for n in backlog or ()):
            refreshed = self._refresh_source_binding(anilist_id, source.binding)
            if refreshed is not source.binding:
                source = EffectiveAiringSource(
                    refreshed, getattr(source, "origin", "binding"), getattr(source, "reason", None)
                )
                updated = self._source_bindings(refreshed)
                additions = [binding for binding in updated if binding not in bindings]
                results.extend(run(lookup, additions))
                bindings.extend(additions)
                results = [results[bindings.index(binding)] for binding in updated]

        merged: dict[int, list[AiringEpisodeCandidate]] = {}
        errors: list[AiringDownloadSelectionError] = []
        fetched_source = False
        for episodes in results:
            if isinstance(episodes, AiringDownloadSelectionError):
                errors.append(episodes)
                continue
            fetched_source = True
            for episode in episodes:
                if episode.episode_number in local:
                    continue
                candidates = merged.setdefault(episode.episode_number, [])
                if not any(
                    item.source == episode.source and item.url == episode.url for item in candidates
                ):
                    candidates.append(episode)

        if not fetched_source and errors:
            raise AiringDownloadSelectionError(
                "all aggregated sources failed: " + "; ".join(str(error) for error in errors)
            ) from errors[-1]
        candidates_by_episode = {number: tuple(merged[number]) for number in sorted(merged)}
        episodes = tuple(candidates[0] for candidates in candidates_by_episode.values())
        return AiringSelection(source, episodes, candidates_by_episode)


AiringEpisodeSelector = AiringDownloadsService
