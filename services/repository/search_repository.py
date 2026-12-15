"""Search repository for anime search and deduplication across sources."""

import time
import threading
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import dataclass, field
from typing import Any

from models.config import settings
from models.anime import SearchResults, AnimeSearchResult
from scrapers.core.search_deadline import (
    SearchDeadlineExceeded,
    current_search_deadline,
    use_search_deadline,
)
from services.repository.search_budget import budget_exhausted, within_search_budget
from services.repository.source_priority import order_sources, record_source_failure
from services.shared_executors import SCRAPER_POOL, cancel_shared_futures, submit_shared
from utils.title_normalization import (
    dedup_signature,
    dedup_signature_fuzzy_key,
    normalize_search_cache_key,
    normalize_title_for_dedup,
    signature_prefix_tokens,
    signatures_merge,
)
from utils.logging import get_logger

from services.repository.search_repository_ranking import (
    SearchRankingMixin as SearchRepositoryRankingMixin,
)
from services.repository.search_repository_readers import SearchRepositoryReadersMixin

__all__ = ["SearchRepository"]

logger = get_logger(__name__)

# Progressive search may reduce a query down to a single word: sources such as
# AnimesDigital only resolve short titles ("Dandadan") and the incremental flow
# starts from one word by design.
_PROGRESSIVE_SEARCH_MIN_WORDS = 1

# Poll interval used only when callers provide a cancellation event so a user
# selection can interrupt the wait before the search deadline is reached.
_CANCEL_POLL_INTERVAL = 0.05

# Minimum spacing between intermediate partial-result snapshots. The first
# results and the final consolidated state always emit immediately; rapid
# source completions in between coalesce into one snapshot.
_PARTIAL_RESULTS_MIN_INTERVAL = 0.12

# Clock seam for partial-result throttling (overridable in tests).
_monotonic = time.monotonic

# Short-lived negative cache for queries whose completed search returned nothing.
# Kept independent from the positive search cache payload and invalidated by
# ``clear_search_cache`` or a positive save.
_NEGATIVE_SEARCH_CACHE_VALUE = True


def _negative_search_cache_key(query: str) -> str:
    # Use strict title normalization so language/season variants such as
    # "Naruto Dublado", "Naruto Legendado" and "Naruto" never share an entry.
    normalized = normalize_title_for_dedup(query) or (query or "").strip().casefold()
    return f"negative:{normalized}"


PartialResultsCallback = Callable[[list[str], dict[str, Any]], None]


@dataclass(frozen=True)
class _SourceSearchOutcome:
    results: list
    completed_at: float
    error: Exception | None = None


_DedupSignature = tuple[str, int | None, frozenset[str]]
_FuzzyKey = tuple[int | None, frozenset[str], tuple[str, ...]]
_FuzzyToken = tuple[str, int]


class _FuzzySignatureBucket:
    """Prefix-indexed signatures within one exact fuzzy-key bucket."""

    def __init__(self) -> None:
        self._postings: dict[_FuzzyToken, set[_DedupSignature]] = {}
        self._ranks: dict[_DedupSignature, int] = {}

    def add(self, signature: _DedupSignature, rank: int, tokens: tuple[_FuzzyToken, ...]) -> None:
        self._ranks[signature] = rank
        for token in tokens:
            self._postings.setdefault(token, set()).add(signature)

    def candidate_signatures(self, signature: _DedupSignature) -> list[_DedupSignature]:
        tokens = signature_prefix_tokens(signature)
        if not tokens:
            return []
        candidates: set[_DedupSignature] = set()
        for token in tokens:
            postings = self._postings.get(token)
            if postings:
                candidates.update(postings)
        return sorted(candidates, key=self._ranks.__getitem__)


class _FuzzySignatureIndex:
    """Index dedup signatures so the fuzzy fallback only probes viable pairs."""

    def __init__(self) -> None:
        self._buckets: dict[_FuzzyKey, _FuzzySignatureBucket] = {}
        self._next_rank = 0

    def add(self, signature: _DedupSignature) -> None:
        rank = self._next_rank
        self._next_rank += 1
        tokens = signature_prefix_tokens(signature)
        if not tokens:
            return
        key = dedup_signature_fuzzy_key(signature)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _FuzzySignatureBucket()
            self._buckets[key] = bucket
        bucket.add(signature, rank, tokens)

    def candidate_signatures(self, signature: _DedupSignature) -> list[_DedupSignature]:
        bucket = self._buckets.get(dedup_signature_fuzzy_key(signature))
        if bucket is None:
            return []
        return bucket.candidate_signatures(signature)


@dataclass
class _SearchState:
    """Mutable working state owned by one search or by the compatibility view."""

    anime_to_urls: defaultdict[str, list] = field(default_factory=lambda: defaultdict(list))
    norm_titles: dict[str, str] = field(default_factory=dict)
    signatures: dict[tuple, str] = field(default_factory=dict)
    signature_index: _FuzzySignatureIndex = field(default_factory=_FuzzySignatureIndex)
    metadata: dict = field(default_factory=dict)
    cancelled_sources: list[str] = field(default_factory=list)
    failed_sources: list[str] = field(default_factory=list)
    populated: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class SearchRepository(SearchRepositoryRankingMixin, SearchRepositoryReadersMixin):
    """Singleton repository for anime search and deduplication.

    Handles:
    - Registering scraper plugins
    - Searching anime across multiple sources
    - Deduplicating results by title normalization
    - Caching search results

    Expected call sequence (implicit ordering contract):
        1. ``clear_search_results()`` — reset state before a new query.
        2. A population step — ``search_anime()`` / ``search_anime_with_word_limit()``
           / ``add_anime()`` (also invoked internally by ``_search_with_incremental_results``).
           A search that runs but finds nothing still counts as populated: the
           ordering was correct, results were simply empty.
        3. A reader — ``get_anime_titles()`` / ``get_anime_titles_with_sources()``.

    Calling a reader before any population step returns an empty list. This used
    to be silent; the ``_populated`` flag now makes that out-of-order case emit a
    WARNING so it is observable in logs (without raising, to avoid breaking flows).
    """

    _instance = None
    _initialized = False

    def __new__(cls):
        if not SearchRepository._instance:
            SearchRepository._instance = super().__new__(cls)
            SearchRepository._initialized = False
        return SearchRepository._instance

    def __init__(self) -> None:
        if SearchRepository._initialized:
            return

        self.sources = {}
        self._snapshot_lock = threading.Lock()
        self._visible_state = _SearchState()

        SearchRepository._initialized = True

    @classmethod
    def reset_singleton(cls) -> None:
        """Reset singleton instance for testing. Use only in test fixtures."""
        cls._instance = None
        cls._initialized = False

    def register(self, plugin) -> None:
        self.sources[plugin.name] = plugin

    def get_active_sources(self) -> list[str]:
        return sorted(list(self.sources.keys()))

    @property
    def anime_to_urls(self):
        """Legacy view of the latest completed or manually populated search."""
        return self._visible_state.anime_to_urls

    @anime_to_urls.setter
    def anime_to_urls(self, value) -> None:
        self._visible_state.anime_to_urls = defaultdict(list, value or {})

    @property
    def norm_titles(self):
        return self._visible_state.norm_titles

    @norm_titles.setter
    def norm_titles(self, value) -> None:
        self._visible_state.norm_titles = dict(value or {})

    @property
    def _sig_idx(self):
        return self._visible_state.signatures

    @_sig_idx.setter
    def _sig_idx(self, value) -> None:
        signatures = dict(value or {})
        self._visible_state.signatures = signatures
        index = _FuzzySignatureIndex()
        for signature in signatures:
            index.add(signature)
        self._visible_state.signature_index = index

    @property
    def _last_search_metadata(self):
        return self._visible_state.metadata

    @_last_search_metadata.setter
    def _last_search_metadata(self, value) -> None:
        self._visible_state.metadata = dict(value or {})

    @property
    def _populated(self):
        return self._visible_state.populated

    @_populated.setter
    def _populated(self, value) -> None:
        self._visible_state.populated = bool(value)

    def clear_search_results(self) -> None:
        """Clear the compatibility view without touching searches in progress."""
        with self._snapshot_lock:
            self._visible_state = _SearchState()

    def clear_search_cache(self, query: str) -> bool:
        """Remove one persistent search result entry for ``query``."""
        from services.repository.episode_cache import clear_episode_cache
        from utils.cache import get_cache

        clear_episode_cache(query)
        cache = get_cache()
        deleted_positive = cache.delete(normalize_search_cache_key(query))
        deleted_negative = cache.delete(_negative_search_cache_key(query))
        return deleted_positive or deleted_negative

    def _build_search_results(self, query: str, state: _SearchState | None = None) -> SearchResults:
        state = state or self._visible_state
        results = []
        for title, sources_list in state.anime_to_urls.items():
            normalized_sources = [
                (url, source, params if isinstance(params, dict) else {})
                for url, source, params in sources_list
            ]
            anime = AnimeSearchResult(
                title=title,
                normalized_title=state.norm_titles.get(title, title),
                sources=tuple(normalized_sources),
            )
            results.append(anime)

        ranked = self._rank_search_results(results, query)
        return SearchResults(query=query, results=tuple(ranked), metadata=dict(state.metadata))

    def _sorted_sources(self, query: str) -> list[tuple]:
        """Start likely working providers first, keeping all others as fallback."""
        priority = settings.plugins.priority_order
        names = list(self.sources) if priority else sorted(self.sources)
        ordered = order_sources(
            [(self.sources[name], name) for name in names], query, priority=priority
        )
        return [(name, plugin) for plugin, name in ordered]

    @staticmethod
    def _search_source(plugin, query: str, deadline: float) -> _SourceSearchOutcome:
        """Run one scraper under a cooperative deadline without mutating the repository."""
        try:
            with use_search_deadline(deadline):
                results = plugin.search_anime(query)
            if not isinstance(results, list):
                raise TypeError(f"{plugin.name} search_anime() must return a list")
            return _SourceSearchOutcome(results or [], time.monotonic())
        except Exception as exc:
            logger.warning(
                "Source '%s' search failed for %r: %r",
                getattr(plugin, "name", "unknown"),
                query,
                exc,
                exc_info=True,
            )
            return _SourceSearchOutcome([], time.monotonic(), error=exc)

    def _search_with_incremental_results(
        self,
        query: str,
        verbose: bool = True,
        state: _SearchState | None = None,
        on_partial_results: PartialResultsCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[str]:
        """Search anime with incremental results respecting configured priority order."""
        state = state or self._visible_state
        if verbose:
            logger.info(f"🔎 Buscando '{query}' em {len(self.sources)} fonte(s)...")

        timed_out_sources: list[str] = []
        cancelled_sources: list[str] = []
        completed_source_names: list[str] = []
        sources = self._sorted_sources(query)
        timeout = settings.performance.http_timeout * 6
        deadline = time.monotonic() + timeout
        budget = current_search_deadline()
        if budget is not None:
            deadline = min(deadline, budget)

        future_to_source: dict = {}
        pending: set = set()

        last_partial_emit: float | None = None
        emitted_with_results = False

        def emit_partial_results(*, force: bool = False) -> None:
            nonlocal last_partial_emit, emitted_with_results
            if on_partial_results is None:
                return
            has_results = bool(state.anime_to_urls)
            now = _monotonic()
            if not force:
                previous_emit = last_partial_emit
                first_results = has_results and not emitted_with_results
                if previous_emit is not None and not first_results:
                    if not has_results:
                        return
                    if now - previous_emit < _PARTIAL_RESULTS_MIN_INTERVAL:
                        return
            titles = list(state.anime_to_urls.keys())
            snapshot = self._build_search_results(query, state)
            pending_names = [
                future_to_source[future] for future in future_to_source if future in pending
            ]
            metadata = {
                "original_query": query,
                "used_query": query,
                "source": "scraper",
                "total_sources": len(sources),
                "completed_sources": list(completed_source_names),
                "pending_sources": pending_names,
                "timed_out_sources": list(dict.fromkeys(timed_out_sources)),
                "cancelled_sources": list(dict.fromkeys(cancelled_sources)),
                "result_count": len(titles),
                "titles_with_sources": snapshot.get_anime_titles_with_sources(),
                "search_results": snapshot,
            }
            last_partial_emit = now
            if has_results:
                emitted_with_results = True
            try:
                on_partial_results(titles, metadata)
            except Exception as exc:
                logger.warning(
                    "Partial results callback failed for %r: %r",
                    query,
                    exc,
                    exc_info=True,
                )

        try:
            for name, plugin in sources:
                future_to_source[
                    submit_shared(SCRAPER_POOL, self._search_source, plugin, query, deadline)
                ] = name
            pending = set(future_to_source)
            completed = 0
            processed: set = set()
            progress_milestones = sorted({1, max(2, len(sources) // 2), len(sources)})
            cancelled = False

            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break

                wait_timeout = remaining
                if cancel_event is not None:
                    wait_timeout = min(remaining, _CANCEL_POLL_INTERVAL)
                done, pending = wait(
                    pending,
                    timeout=wait_timeout,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    continue

                completed += len(done)
                if verbose:
                    while progress_milestones and completed >= progress_milestones[0]:
                        milestone = progress_milestones.pop(0)
                        logger.info(f"   ⏳ {milestone}/{len(sources)} fontes responderam...")

                for future, source in future_to_source.items():
                    if future not in done or future in processed:
                        continue
                    processed.add(future)
                    outcome = future.result()
                    if outcome.completed_at >= deadline or isinstance(
                        outcome.error, SearchDeadlineExceeded
                    ):
                        timed_out_sources.append(source)
                        continue
                    if outcome.error is not None:
                        record_source_failure(source)
                        state.failed_sources.append(source)
                        continue

                    for anime in outcome.results:
                        self._add_anime_to_state(
                            state, anime.title, anime.url, anime.source, anime.params
                        )
                    completed_source_names.append(source)

                if pending:
                    emit_partial_results()

            not_done = pending
            done = set(future_to_source) - not_done
            if not_done:
                if cancelled:
                    cancelled_sources.extend(future_to_source[future] for future in not_done)
                    if verbose:
                        logger.info(
                            f"   ⏹️  Busca interrompida; usando respostas de {len(done)} fonte(s)"
                        )
                else:
                    timed_out_sources.extend(future_to_source[future] for future in not_done)
                    if verbose:
                        logger.info(
                            f"   ⏱️  Prazo atingido; usando respostas de {len(done)} fonte(s)"
                        )
                for future in not_done:
                    future.cancel()

            timed_out_sources = list(dict.fromkeys(timed_out_sources))
            cancelled_sources = list(dict.fromkeys(cancelled_sources))
            state.cancelled_sources = cancelled_sources
            if timed_out_sources:
                for source in timed_out_sources:
                    record_source_failure(source)
                logger.warning(
                    "Timeout ao buscar fontes de anime: {}", ", ".join(timed_out_sources)
                )

            emit_partial_results(force=True)

            if verbose:
                count = len(state.anime_to_urls)
                total = len(self.sources)
                if total > 1 and count > 0:
                    logger.info(f"✓ {count} resultado(s) de {total} fonte(s)")
        finally:
            # Cancel only this call's work; retire the pool if late tasks still run
            # so they cannot occupy shared workers needed by subsequent searches.
            cancel_shared_futures(SCRAPER_POOL, future_to_source)

        return timed_out_sources

    def _try_cache(self, query: str, verbose: bool) -> tuple[dict | None, int]:
        """Check cache for query. Returns (cached_data, check_time_ms)."""
        start = time.time()
        try:
            from utils.cache import get_cache

            cached = get_cache().get(normalize_search_cache_key(query))
        except Exception as exc:
            logger.warning(
                "Erro ao acessar cache de busca para %r: %r",
                query,
                exc,
                exc_info=True,
            )
            cached = None
        return cached, int((time.time() - start) * 1000)

    def _save_cache(self, query: str, verbose: bool, state: _SearchState | None = None) -> None:
        state = state or self._visible_state
        try:
            from utils.cache import get_cache

            cache = get_cache()
            cache.set(
                normalize_search_cache_key(query),
                dict(state.anime_to_urls),
                ttl=settings.cache.search_cache_ttl_seconds,
            )
            cache.delete(_negative_search_cache_key(query))
        except Exception as exc:
            logger.warning(
                "Erro ao salvar cache de busca para %r: %r",
                query,
                exc,
                exc_info=True,
            )

    def _has_negative_cache(self, query: str) -> bool:
        try:
            if settings.cache.negative_search_cache_ttl_seconds <= 0:
                return False
            from utils.cache import get_cache

            return get_cache().get(_negative_search_cache_key(query)) is not None
        except Exception as exc:
            logger.warning(
                "Erro ao consultar cache negativo para %r: %r",
                query,
                exc,
                exc_info=True,
            )
            return False

    def _save_negative_cache(self, query: str) -> None:
        try:
            ttl = settings.cache.negative_search_cache_ttl_seconds
            if ttl <= 0:
                return
            from utils.cache import get_cache

            get_cache().set(
                _negative_search_cache_key(query),
                _NEGATIVE_SEARCH_CACHE_VALUE,
                ttl=ttl,
            )
        except Exception as exc:
            logger.warning(
                "Erro ao salvar cache negativo para %r: %r",
                query,
                exc,
                exc_info=True,
            )

    def _build_empty_cache_result(
        self, query: str, cache_check_ms: int, search_start: float
    ) -> SearchResults:
        total_ms = int((time.time() - search_start) * 1000)
        state = _SearchState(populated=True)
        state.metadata = {
            "original_query": query,
            "used_query": query,
            "used_words": len(query.split()),
            "total_words": len(query.split()),
            "min_words": _PROGRESSIVE_SEARCH_MIN_WORDS,
            "source": "cache",
            "cache_hit": True,
            "cache_age_seconds": 0,
            "scraper_sources": [],
            "timed_out_sources": [],
            "cancelled_sources": [],
            "cache_check_time_ms": cache_check_ms,
            "scraper_execution_time_ms": 0,
            "total_execution_time_ms": total_ms,
        }
        result = self._build_search_results(query, state)
        self._publish_state(state)
        return result

    def _collect_scraper_sources(self, state: _SearchState | None = None) -> list[str]:
        state = state or self._visible_state
        return sorted({src for entries in state.anime_to_urls.values() for _, src, _ in entries})

    def add_anime(self, title: str, url: str, source: str, params: dict | None = None) -> None:
        """Add anime to the legacy/manual view, never to an active search."""
        with self._snapshot_lock:
            self._add_anime_to_state(self._visible_state, title, url, source, params)

    @staticmethod
    def _add_anime_to_state(
        state: _SearchState, title: str, url: str, source: str, params: dict | None = None
    ) -> None:
        """Add a result to one state using normalized-title deduplication."""
        with state.lock:
            state.populated = True
            params = params or {}
            normalized_title = normalize_title_for_dedup(title)
            if not normalized_title:
                logger.warning(
                    "Ignoring invalid anime search result from {}: title={!r}, url={!r}",
                    source,
                    title,
                    url,
                )
                return

            state.norm_titles[title] = normalized_title

            signature = dedup_signature(title)
            existing_title = state.signatures.get(signature)
            if existing_title is None:
                # Fuzzy fallback: bridge minor cross-source transliteration variance
                # ("Caramelise" vs "Carameliser") so entries still merge for fallback.
                # The index pre-filters by exact prerequisites + prefix tokens;
                # candidates are ordered by insertion so the first merge wins as before.
                for existing_sig in state.signature_index.candidate_signatures(signature):
                    if signatures_merge(signature, existing_sig):
                        existing_title = state.signatures[existing_sig]
                        break

            if existing_title is not None:
                state.anime_to_urls[existing_title].append((url, source, params))
                return

            state.signatures[signature] = title
            state.signature_index.add(signature)
            state.anime_to_urls[title].append((url, source, params))

    def _publish_state(self, state: _SearchState) -> None:
        """Publish the complete latest search for compatibility readers."""
        with self._snapshot_lock:
            self._visible_state = state

    def _guard_sources(self, query: str) -> SearchResults | None:
        if not self.sources:
            logger.info("\n❌ Erro: Nenhum plugin carregado!")
            logger.info("Verifique se os plugins estão instalados em plugins/")
            return SearchResults(query=query, results=(), metadata={})
        return None

    @within_search_budget
    def search_anime(
        self,
        query: str,
        verbose: bool = True,
        on_partial_results: PartialResultsCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SearchResults:
        """Search for anime across all registered sources.

        Uses progressive search: starts with full query, decreases words if no results.
        Caches results for faster retrieval on subsequent queries.
        """
        search_start = time.time()

        if self._guard_sources(query):
            state = _SearchState(populated=True)
            state.metadata = {"original_query": query, "used_query": query, "source": None}
            result = self._build_search_results(query, state)
            self._publish_state(state)
            return result

        cached_data, cache_check_ms = self._try_cache(query, verbose)

        if cached_data and isinstance(cached_data, dict):
            if verbose:
                logger.info(f"ℹ️  Usando cache para '{query}' ({len(cached_data)} animes)")
            state = _SearchState()
            for anime_title, sources_list in cached_data.items():
                for url, source, params in order_sources(sources_list, anime_title):
                    self._add_anime_to_state(state, anime_title, url, source, params)
            total_ms = int((time.time() - search_start) * 1000)
            state.metadata = {
                "original_query": query,
                "used_query": query,
                "used_words": len(query.split()),
                "total_words": len(query.split()),
                "min_words": _PROGRESSIVE_SEARCH_MIN_WORDS,
                "source": "cache",
                "cache_hit": True,
                "cache_age_seconds": 0,
                "scraper_sources": [],
                "timed_out_sources": [],
                "cancelled_sources": [],
                "cache_check_time_ms": cache_check_ms,
                "scraper_execution_time_ms": 0,
                "total_execution_time_ms": total_ms,
            }
            result = self._build_search_results(query, state)
            self._publish_state(state)
            return result

        if self._has_negative_cache(query):
            if verbose:
                logger.info(f"ℹ️  Usando cache negativo para '{query}' (0 animes)")
            return self._build_empty_cache_result(query, cache_check_ms, search_start)

        words = query.split()
        min_words = _PROGRESSIVE_SEARCH_MIN_WORDS
        scraper_start = time.time()
        timed_out_sources: list[str] = []
        last_used_query = query
        last_used_words = len(words)
        state = _SearchState()
        all_word_attempts_exhausted = True
        incomplete_source_attempt = False

        for num_words in range(len(words), min_words - 1, -1):
            if budget_exhausted():
                all_word_attempts_exhausted = False
                break
            partial_query = " ".join(words[:num_words])
            last_used_query = partial_query
            last_used_words = num_words
            attempt_state = _SearchState()
            if on_partial_results is None and cancel_event is None:
                timed_out_sources = self._search_with_incremental_results(
                    partial_query, verbose=verbose, state=attempt_state
                )
            else:
                timed_out_sources = self._search_with_incremental_results(
                    partial_query,
                    verbose=verbose,
                    state=attempt_state,
                    on_partial_results=on_partial_results,
                    cancel_event=cancel_event,
                )
            state = attempt_state
            if timed_out_sources or attempt_state.failed_sources:
                incomplete_source_attempt = True

            if len(state.anime_to_urls) > 0:
                if verbose and num_words < len(words):
                    logger.info(
                        f"ℹ️  Busca com: '{partial_query}' ({num_words}/{len(words)} palavras)"
                    )
                break
            elif verbose and num_words < len(words):
                logger.info(
                    f"ℹ️  0 resultados com '{partial_query}' ({num_words} palavras) → tentando com menos..."
                )
            if cancel_event is not None and cancel_event.is_set():
                all_word_attempts_exhausted = False
                break

        if state.anime_to_urls:
            self._save_cache(query, verbose, state)
        elif (
            all_word_attempts_exhausted
            and not incomplete_source_attempt
            and not state.cancelled_sources
            and not budget_exhausted()
        ):
            self._save_negative_cache(query)

        state.metadata = {
            "original_query": query,
            "used_query": last_used_query,
            "used_words": last_used_words,
            "total_words": len(words),
            "min_words": min_words,
            "source": "scraper",
            "cache_hit": False,
            "cache_age_seconds": None,
            "scraper_sources": self._collect_scraper_sources(state),
            "timed_out_sources": timed_out_sources,
            "cancelled_sources": list(state.cancelled_sources),
            "cache_check_time_ms": cache_check_ms,
            "scraper_execution_time_ms": int((time.time() - scraper_start) * 1000),
            "total_execution_time_ms": int((time.time() - search_start) * 1000),
        }
        state.populated = True
        result = self._build_search_results(query, state)
        self._publish_state(state)
        return result

    @within_search_budget
    def search_anime_with_word_limit(
        self,
        query: str,
        word_limit: int,
        verbose: bool = True,
        on_partial_results: PartialResultsCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SearchResults:
        """Search anime using only the first `word_limit` words of query.

        Useful for progressive search where user wants to continue with fewer words.
        """
        if self._guard_sources(query):
            state = _SearchState(populated=True)
            state.metadata = {"original_query": query, "used_query": query, "source": None}
            result = self._build_search_results(query, state)
            self._publish_state(state)
            return result

        words = query.split()
        min_words = _PROGRESSIVE_SEARCH_MIN_WORDS
        word_limit = max(min_words, min(word_limit, len(words)))
        limited_query = " ".join(words[:word_limit])

        state = _SearchState()
        state.metadata = {
            "original_query": query,
            "used_query": limited_query,
            "used_words": word_limit,
            "total_words": len(words),
            "min_words": min_words,
        }

        if on_partial_results is None and cancel_event is None:
            timed_out_sources = self._search_with_incremental_results(limited_query, verbose, state)
        else:
            timed_out_sources = self._search_with_incremental_results(
                limited_query,
                verbose,
                state,
                on_partial_results=on_partial_results,
                cancel_event=cancel_event,
            )
        state.metadata["timed_out_sources"] = timed_out_sources
        state.metadata["cancelled_sources"] = list(state.cancelled_sources)
        # A search ran (correct ordering) even if it found nothing.
        state.populated = True
        result = self._build_search_results(query, state)
        self._publish_state(state)
        return result
