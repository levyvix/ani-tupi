"""Title resolution for manual anime searches."""

from __future__ import annotations

import time
from concurrent.futures import FIRST_COMPLETED, wait
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from pydantic import ValidationError
from thefuzz import fuzz

from models.config import settings
from models.models import AniListAnime, AnimeTitleResolution, AnimeMetadataEntry
from services.anilist.anime_catalog_operations import (
    consume_anilist_search_status,
    reset_anilist_search_status,
)
from services.anilist.client import anilist_client
from services.anime.metadata_provider import (
    consume_last_search_status,
    get_metadata_provider,
    reset_last_search_status,
)
from services.shared_executors import (
    DISCOVERY_POOL,
    TITLE_RESOLUTION_POOL,
    cancel_shared_futures,
    submit_shared,
)
from utils.title_normalization import normalize_search_cache_key
from utils.cache import get_cache
from utils.logging import get_logger

__all__ = [
    "AniListTitleResolver",
    "AnimeTitleResolver",
    "MetadataProviderTitleResolver",
    "ProviderResolutionResult",
    "ProviderResolutionStatus",
    "TenraiTitleResolver",
    "TitleResolverProvider",
]

logger = get_logger(__name__)

_NEGATIVE_CACHE_FIELD = "__negative__"


class ProviderResolutionStatus(str, Enum):
    """Outcome category for one title-resolution provider call."""

    FOUND = "found"
    CONFIRMED_MISS = "confirmed_miss"
    TRANSIENT_ERROR = "transient_error"


@dataclass(frozen=True)
class ProviderResolutionResult:
    """Resolution outcome preserving whether a miss was clean or transient."""

    status: ProviderResolutionStatus
    resolution: AnimeTitleResolution | None = None


@dataclass(frozen=True)
class _ResolutionAttempt:
    resolution: AnimeTitleResolution | None
    confirmed_miss: bool


class TitleResolverProvider(Protocol):
    """Provider interface for external title resolution."""

    name: str

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        """Resolve a user query into a canonical anime title."""
        ...


def _unique_aliases(values: list[str | None]) -> tuple[str, ...]:
    aliases: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        normalized = value.strip()
        if not normalized:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        aliases.append(normalized)
    return tuple(aliases)


def _calculate_confidence(query: str, candidates: tuple[str, ...]) -> int:
    if not candidates:
        return 0
    query_text = query.strip().lower()
    return max(
        max(
            fuzz.token_sort_ratio(query_text, candidate.lower()),
            fuzz.WRatio(query_text, candidate.lower()),
        )
        for candidate in candidates
    )


def _run_with_timeout(fn, timeout: float):
    future = submit_shared(DISCOVERY_POOL, fn)
    try:
        return future.result(timeout=timeout)
    except FutureTimeoutError:
        cancel_shared_futures(DISCOVERY_POOL, (future,))
        raise


def _miss() -> ProviderResolutionResult:
    return ProviderResolutionResult(ProviderResolutionStatus.CONFIRMED_MISS)


def _transient_failure() -> ProviderResolutionResult:
    return ProviderResolutionResult(ProviderResolutionStatus.TRANSIENT_ERROR)


def _search_anilist_with_status(query: str) -> tuple[list[AniListAnime], bool]:
    """Run AniList search and report whether parsing failed transiently."""
    reset_anilist_search_status()
    try:
        results = anilist_client.search_anime(query)
    except BaseException:
        consume_anilist_search_status()
        raise
    return results, bool(consume_anilist_search_status())


@dataclass(frozen=True)
class AniListTitleResolver:
    """Resolve titles using AniList search results."""

    name: str = "anilist"

    def resolve_with_status(self, query: str) -> ProviderResolutionResult:
        try:
            outcome = _run_with_timeout(
                lambda: _search_anilist_with_status(query),
                settings.search.title_resolution_timeout_seconds,
            )
        except FutureTimeoutError:
            logger.warning("AniList title resolution timed out for '%s'", query)
            return _transient_failure()
        except Exception as exc:
            logger.warning(
                "AniList title resolution failed for '%s': %r",
                query,
                exc,
                exc_info=True,
            )
            return _transient_failure()

        if isinstance(outcome, tuple) and len(outcome) == 2:
            results, transient_failure = outcome
        else:
            # Backward-compatible seam for tests patching _run_with_timeout with
            # a plain result list.
            results, transient_failure = outcome, False
        if transient_failure:
            return _transient_failure()

        if not results:
            return _miss()

        best_match: AniListAnime | None = None
        best_aliases: tuple[str, ...] = ()
        best_confidence = -1

        for result in results:
            aliases = _unique_aliases(
                [
                    result.title.romaji,
                    result.title.english,
                    result.title.native,
                ]
            )
            confidence = _calculate_confidence(query, aliases)
            if confidence > best_confidence:
                best_match = result
                best_aliases = aliases
                best_confidence = confidence

        if best_match is None:
            return _miss()

        resolved_title = (
            best_match.title.romaji or best_match.title.english or best_match.title.native or ""
        ).strip()
        if not resolved_title:
            return _miss()

        return ProviderResolutionResult(
            ProviderResolutionStatus.FOUND,
            AnimeTitleResolution(
                original_query=query,
                resolved_title=resolved_title,
                provider=self.name,
                confidence=best_confidence,
                aliases=best_aliases,
            ),
        )

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        return self.resolve_with_status(query).resolution


@dataclass(frozen=True)
class TenraiTitleResolver:
    """Resolve titles using Tenrai as a fallback provider."""

    name: str = "tenrai"

    def resolve_with_status(self, query: str) -> ProviderResolutionResult:
        reset_last_search_status()
        try:
            results = get_metadata_provider().search_anime(query, limit=5)
        except Exception as exc:
            logger.warning(
                "Metadata title resolution failed for '%s': %r",
                query,
                exc,
                exc_info=True,
            )
            return _transient_failure()
        if consume_last_search_status() and not results:
            return _transient_failure()

        if not results:
            return _miss()

        best_match: AnimeMetadataEntry | None = None
        best_aliases: tuple[str, ...] = ()
        best_confidence = -1

        for result in results:
            aliases = _unique_aliases(
                [
                    result.title,
                    result.title_english,
                    result.title_japanese,
                    *result.synonyms,
                    *[
                        title_item.get("title")
                        for title_item in result.titles
                        if isinstance(title_item, dict)
                    ],
                ]
            )
            confidence = _calculate_confidence(query, aliases)
            if confidence > best_confidence:
                best_match = result
                best_aliases = aliases
                best_confidence = confidence

        if best_match is None:
            return _miss()

        resolved_title = (best_match.title or best_match.title_english or "").strip()
        if not resolved_title:
            return _miss()

        return ProviderResolutionResult(
            ProviderResolutionStatus.FOUND,
            AnimeTitleResolution(
                original_query=query,
                resolved_title=resolved_title,
                provider=self.name,
                confidence=best_confidence,
                aliases=best_aliases,
            ),
        )

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        return self.resolve_with_status(query).resolution


# Backward-compatible name for callers using the former generic resolver.
MetadataProviderTitleResolver = TenraiTitleResolver


def _resolve_provider(provider: TitleResolverProvider, query: str) -> ProviderResolutionResult:
    """Invoke one provider while classifying misses versus transient failures."""
    resolve_with_status = getattr(provider, "resolve_with_status", None)
    try:
        if callable(resolve_with_status):
            outcome = resolve_with_status(query)
            if isinstance(outcome, ProviderResolutionResult):
                return outcome
        result = provider.resolve(query)
    except Exception as exc:
        logger.warning(
            "Title resolution provider '%s' failed for '%s': %r",
            getattr(provider, "name", type(provider).__name__),
            query,
            exc,
            exc_info=True,
        )
        return _transient_failure()
    if result is None:
        return _miss()
    return ProviderResolutionResult(ProviderResolutionStatus.FOUND, result)


class AnimeTitleResolver:
    """Resolve anime titles with cache and provider fallback."""

    def __init__(
        self,
        providers: list[TitleResolverProvider] | None = None,
        cache=None,
    ) -> None:
        self.providers = providers or [AniListTitleResolver(), TenraiTitleResolver()]
        self.cache = cache or get_cache()

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        normalized_query = query.strip()
        if not normalized_query or not settings.search.enable_title_resolution:
            return None

        cache_key = self._cache_key(normalized_query)
        cached = self.cache.get(cache_key)
        if cached is not None:
            if isinstance(cached, dict) and cached.get(_NEGATIVE_CACHE_FIELD) is True:
                logger.debug("Using cached negative title resolution for '%s'", query)
                return None
            try:
                result = AnimeTitleResolution.model_validate(cached)
                logger.debug("Using cached title resolution for '%s'", query)
                return result
            except (ValidationError, TypeError, ValueError) as exc:
                logger.warning(
                    "Failed to validate cached title resolution for '%s': %r",
                    query,
                    exc,
                    exc_info=True,
                )

        attempt = self._resolve_from_providers(normalized_query)
        if attempt.resolution is None:
            negative_ttl = settings.search.title_resolution_negative_cache_ttl_seconds
            if attempt.confirmed_miss and negative_ttl > 0:
                self.cache.set(
                    cache_key,
                    {_NEGATIVE_CACHE_FIELD: True},
                    ttl=negative_ttl,
                )
            return None

        self.cache.set(
            cache_key,
            attempt.resolution.model_dump(),
            ttl=settings.search.title_resolution_cache_ttl_seconds,
        )
        return attempt.resolution

    def _resolve_from_providers(self, query: str) -> _ResolutionAttempt:
        """Resolve with providers running concurrently under one deadline.

        Providers are submitted in preference order to the shared title-resolution
        pool. The first provider in that order with a valid result wins; once all
        providers preferred over a completed result have also finished, that
        result is returned without waiting for lower-preference providers. A slow
        higher-preference provider is still allowed to win until the shared
        overall timeout, so provider order stays deterministic and AniList
        remains preferred over Tenrai whenever it returns a valid resolution in
        time.
        """
        providers = list(self.providers)
        if not providers:
            return _ResolutionAttempt(None, confirmed_miss=False)

        timeout = settings.search.title_resolution_timeout_seconds
        deadline = time.monotonic() + timeout
        futures = []
        try:
            for provider in providers:
                futures.append(
                    submit_shared(TITLE_RESOLUTION_POOL, _resolve_provider, provider, query)
                )
        except BaseException:
            cancel_shared_futures(TITLE_RESOLUTION_POOL, futures)
            raise

        outcomes: list[ProviderResolutionResult | None] = [None] * len(futures)
        completed: set[int] = set()
        pending = set(range(len(futures)))
        timed_out = False

        try:
            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                done, _ = wait(
                    [futures[index] for index in pending],
                    timeout=remaining,
                    return_when=FIRST_COMPLETED,
                )
                for index in list(pending):
                    future = futures[index]
                    if future not in done:
                        continue
                    pending.discard(index)
                    completed.add(index)
                    try:
                        outcomes[index] = future.result()
                    except Exception as exc:
                        logger.warning(
                            "Title resolution provider '%s' failed for '%s': %r",
                            providers[index].name,
                            query,
                            exc,
                            exc_info=True,
                        )
                        outcomes[index] = _transient_failure()

                for index in range(len(futures)):
                    if index not in completed:
                        break
                    outcome = outcomes[index]
                    if outcome is not None and outcome.resolution is not None:
                        return _ResolutionAttempt(outcome.resolution, confirmed_miss=False)
                if not pending:
                    break
        finally:
            pending_futures = [futures[index] for index in sorted(pending)]
            if pending_futures:
                cancel_shared_futures(TITLE_RESOLUTION_POOL, pending_futures)

        if timed_out:
            logger.warning("Title resolution timed out for '%s'", query)
        for outcome in outcomes:
            if outcome is not None and outcome.resolution is not None:
                return _ResolutionAttempt(outcome.resolution, confirmed_miss=False)

        confirmed_miss = (
            not timed_out
            and bool(providers)
            and all(
                outcome is not None and outcome.status is ProviderResolutionStatus.CONFIRMED_MISS
                for outcome in outcomes
            )
        )
        return _ResolutionAttempt(None, confirmed_miss=confirmed_miss)

    @staticmethod
    def _cache_key(query: str) -> str:
        return f"title-resolution:anime:{normalize_search_cache_key(query, language='any')}"
