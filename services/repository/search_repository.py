"""Search repository for anime search and deduplication across sources."""

import time
import re
import threading
from collections import defaultdict
from os import cpu_count
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from models.config import settings
from models.anime import SearchResults, SearchMetadata, AnimeSearchResult
from scrapers.core.search_deadline import (
    SearchDeadlineExceeded,
    current_search_deadline,
    use_search_deadline,
)
from services.repository.search_budget import budget_exhausted, within_search_budget
from services.repository.source_priority import order_sources, record_source_failure
from utils.title_normalization import (
    dedup_signature,
    get_compact_normalized_title_key,
    normalize_search_cache_key,
    normalize_title_for_dedup,
    signatures_merge,
)
from utils.logging import get_logger
from utils.title_utils import normalize_title_for_filter

__all__ = ["SearchRepository"]

logger = get_logger(__name__)

# Progressive search may reduce a query down to a single word: sources such as
# AnimesDigital only resolve short titles ("Dandadan") and the incremental flow
# starts from one word by design.
_PROGRESSIVE_SEARCH_MIN_WORDS = 1


@dataclass(frozen=True)
class _SourceSearchOutcome:
    results: list
    completed_at: float
    error: Exception | None = None


@dataclass
class _SearchState:
    """Mutable working state owned by one search or by the compatibility view."""

    anime_to_urls: defaultdict[str, list] = field(default_factory=lambda: defaultdict(list))
    norm_titles: dict[str, str] = field(default_factory=dict)
    signatures: dict[tuple, str] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)
    populated: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class SearchRepository:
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
        self._visible_state.signatures = dict(value or {})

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
        return get_cache().delete(normalize_search_cache_key(query))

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

    @staticmethod
    def _strip_dublado(text: str) -> str:
        return text.replace(" dublado ", " ").replace(" dublado", "").replace("dublado ", "")

    @staticmethod
    def _normalize_for_similarity(text: str) -> str:
        text = SearchRepository._normalize_for_filter(text)
        return get_compact_normalized_title_key(SearchRepository._strip_dublado(text))

    @staticmethod
    def _normalize_words_for_similarity(text: str) -> list[str]:
        text = SearchRepository._normalize_for_filter(text)
        return SearchRepository._strip_dublado(text).split()

    @staticmethod
    def _contains_word_sequence(haystack: list[str], needle: list[str]) -> bool:
        if not needle:
            return True
        it = iter(haystack)
        return all(any(word == candidate for candidate in it) for word in needle)

    @staticmethod
    def _extract_numeric_tokens(text: str) -> list[str]:
        return re.findall(r"\d+", text)

    @staticmethod
    def _extract_result_title(result) -> str:
        return result.title if hasattr(result, "title") else result[1]

    @staticmethod
    def _title_features(title: str) -> tuple[str, str, list[str]]:
        norm = SearchRepository._normalize_for_filter(title)
        compact = SearchRepository._normalize_for_similarity(title)
        words = SearchRepository._normalize_words_for_similarity(title)
        return norm, compact, words

    @staticmethod
    def _fuzz_score(norm_a: str, compact_a: str, norm_b: str, compact_b: str) -> int:
        from thefuzz import fuzz

        return max(
            fuzz.ratio(norm_a, norm_b),
            fuzz.partial_ratio(norm_a, norm_b),
            fuzz.token_sort_ratio(norm_a, norm_b),
            fuzz.ratio(compact_a, compact_b),
        )

    @staticmethod
    def _apply_word_count_adjustment(score: int, title_words: list, ref_words: list) -> int:
        if len(title_words) < len(ref_words):
            if title_words == ref_words[: len(title_words)]:
                return 0
            return max(0, score - 50)
        elif len(title_words) > len(ref_words):
            return min(100, score + min(30, (len(title_words) - len(ref_words)) * 5))
        return score

    @staticmethod
    def _rank_search_results(
        results: list[AnimeSearchResult], query: str
    ) -> list[AnimeSearchResult]:
        """Rank search results by similarity to query."""
        norm_query, compact_query, query_words = SearchRepository._title_features(query)

        scored = []
        for result in results:
            title = SearchRepository._extract_result_title(result)
            norm_title, compact_title, title_words = SearchRepository._title_features(title)

            score = SearchRepository._fuzz_score(
                norm_query, compact_query, norm_title, compact_title
            )

            if query_words and title_words[: len(query_words)] == query_words:
                score = min(100, score + 45)
            elif query_words and all(w in title_words for w in query_words):
                score = min(100, score + 25)
            elif norm_query in norm_title:
                score = min(100, score + 15)
            elif compact_query in compact_title:
                score = min(100, score + 10)

            score = SearchRepository._apply_word_count_adjustment(score, title_words, query_words)
            is_prefix = int(bool(query_words and title_words[: len(query_words)] == query_words))
            scored.append((result, score, is_prefix, len(title_words), title))

        scored.sort(key=lambda x: (-x[1], -x[2], x[3], x[4]))
        return [x[0] for x in scored]

    @staticmethod
    def _rank_search_results_with_reference(
        results: list[AnimeSearchResult | tuple[str, str]], reference_title: str
    ) -> list[AnimeSearchResult | tuple[str, str]]:
        """Rank results using a canonical reference title."""
        reference_title = reference_title.split(" / ")[0]
        ref_norm, ref_compact, ref_words = SearchRepository._title_features(reference_title)
        ref_numbers = SearchRepository._extract_numeric_tokens(reference_title)

        scored = []
        for result in results:
            title = SearchRepository._extract_result_title(result)
            norm_title, compact_title, title_words = SearchRepository._title_features(title)
            title_numbers = SearchRepository._extract_numeric_tokens(title)

            score = SearchRepository._fuzz_score(ref_norm, ref_compact, norm_title, compact_title)

            if ref_words and title_words[: len(ref_words)] == ref_words:
                score = min(100, score + 40)
            elif ref_norm in norm_title:
                score = min(100, score + 20)
            elif ref_compact in compact_title:
                score = min(100, score + 10)

            if SearchRepository._contains_word_sequence(title_words, ref_words):
                score = min(100, score + 25)
            else:
                score = max(0, score - 25)

            if ref_numbers:
                if all(n in title_numbers for n in ref_numbers):
                    score = min(100, score + 25)
                elif any(n in title_numbers for n in ref_numbers):
                    score = min(100, score + 10)
                else:
                    score = max(0, score - 15)

            score = SearchRepository._apply_word_count_adjustment(score, title_words, ref_words)
            scored.append((result, score, len(title_words), title))

        scored.sort(key=lambda x: (-x[1], x[2], x[3]))
        return [x[0] for x in scored]

    @staticmethod
    def _normalize_for_filter(text: str) -> str:
        return normalize_title_for_filter(text)

    @staticmethod
    def _matches_filter_query(title: str, filter_by_query: str) -> bool:
        query_norm = SearchRepository._normalize_for_filter(filter_by_query)
        title_norm = SearchRepository._normalize_for_filter(title)
        query_compact = get_compact_normalized_title_key(query_norm)
        title_compact = get_compact_normalized_title_key(title_norm)
        query_words = query_norm.split()
        title_words = title_norm.split()
        return (
            query_norm in title_norm
            or query_compact in title_compact
            or all(w in title_words for w in query_words)
        )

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
        self, query: str, verbose: bool = True, state: _SearchState | None = None
    ) -> list[str]:
        """Search anime with incremental results respecting configured priority order."""
        state = state or self._visible_state
        if verbose:
            logger.info(f"🔎 Buscando '{query}' em {len(self.sources)} fonte(s)...")

        n_cpu = cpu_count() or 10
        executor = ThreadPoolExecutor(max_workers=min(len(self.sources), n_cpu))
        has_pending_sources = False
        timed_out_sources: list[str] = []
        sources = self._sorted_sources(query)
        timeout = settings.performance.http_timeout * 6
        deadline = time.monotonic() + timeout
        budget = current_search_deadline()
        if budget is not None:
            deadline = min(deadline, budget)

        try:
            future_to_source = {
                executor.submit(self._search_source, plugin, query, deadline): name
                for name, plugin in sources
            }
            pending = set(future_to_source)
            completed = 0
            progress_milestones = sorted({1, max(2, len(sources) // 2), len(sources)})

            while pending:
                done, pending = wait(
                    pending,
                    timeout=max(0.0, deadline - time.monotonic()),
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    break

                completed += len(done)
                if verbose:
                    while progress_milestones and completed >= progress_milestones[0]:
                        milestone = progress_milestones.pop(0)
                        logger.info(f"   ⏳ {milestone}/{len(sources)} fontes responderam...")

            not_done = pending
            done = set(future_to_source) - not_done
            if not_done:
                has_pending_sources = True
                timed_out_sources.extend(future_to_source[future] for future in not_done)
                if verbose:
                    logger.info(f"   ⏱️  Prazo atingido; usando respostas de {len(done)} fonte(s)")
                for future in not_done:
                    future.cancel()

            for future, source in future_to_source.items():
                if future not in done:
                    continue
                outcome = future.result()
                if outcome.completed_at >= deadline or isinstance(
                    outcome.error, SearchDeadlineExceeded
                ):
                    timed_out_sources.append(source)
                    continue
                if outcome.error is not None:
                    record_source_failure(source)
                    continue

                for anime in outcome.results:
                    self._add_anime_to_state(
                        state, anime.title, anime.url, anime.source, anime.params
                    )

            timed_out_sources = list(dict.fromkeys(timed_out_sources))
            if timed_out_sources:
                for source in timed_out_sources:
                    record_source_failure(source)
                logger.warning(
                    "Timeout ao buscar fontes de anime: {}", ", ".join(timed_out_sources)
                )

            if verbose:
                count = len(state.anime_to_urls)
                total = len(self.sources)
                if total > 1 and count > 0:
                    logger.info(f"✓ {count} resultado(s) de {total} fonte(s)")
        finally:
            executor.shutdown(wait=not has_pending_sources, cancel_futures=has_pending_sources)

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

            get_cache().set(
                normalize_search_cache_key(query),
                dict(state.anime_to_urls),
                ttl=settings.cache.search_cache_ttl_seconds,
            )
        except Exception as exc:
            logger.warning(
                "Erro ao salvar cache de busca para %r: %r",
                query,
                exc,
                exc_info=True,
            )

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
                for existing_sig, candidate_title in state.signatures.items():
                    if signatures_merge(signature, existing_sig):
                        existing_title = candidate_title
                        break

            if existing_title is not None:
                state.anime_to_urls[existing_title].append((url, source, params))
                return

            state.signatures[signature] = title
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
    def search_anime(self, query: str, verbose: bool = True) -> SearchResults:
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
                "cache_check_time_ms": cache_check_ms,
                "scraper_execution_time_ms": 0,
                "total_execution_time_ms": total_ms,
            }
            result = self._build_search_results(query, state)
            self._publish_state(state)
            return result

        words = query.split()
        min_words = _PROGRESSIVE_SEARCH_MIN_WORDS
        scraper_start = time.time()
        timed_out_sources: list[str] = []
        last_used_query = query
        last_used_words = len(words)
        state = _SearchState()

        for num_words in range(len(words), min_words - 1, -1):
            if budget_exhausted():
                break
            partial_query = " ".join(words[:num_words])
            last_used_query = partial_query
            last_used_words = num_words
            attempt_state = _SearchState()
            timed_out_sources = self._search_with_incremental_results(
                partial_query, verbose=verbose, state=attempt_state
            )
            state = attempt_state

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

        if state.anime_to_urls:
            self._save_cache(query, verbose, state)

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
        self, query: str, word_limit: int, verbose: bool = True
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

        timed_out_sources = self._search_with_incremental_results(limited_query, verbose, state)
        state.metadata["timed_out_sources"] = timed_out_sources
        # A search ran (correct ordering) even if it found nothing.
        state.populated = True
        result = self._build_search_results(query, state)
        self._publish_state(state)
        return result

    def get_search_metadata(self, search_results: SearchResults | None = None) -> SearchMetadata:
        """Get metadata about the last search performed."""
        metadata = (
            search_results.metadata if search_results is not None else self._last_search_metadata
        )
        if not metadata:
            return SearchMetadata(
                original_query=None,
                used_query=None,
                used_words=None,
                total_words=None,
                min_words=None,
                variant_tested=None,
                variant_index=None,
                total_variants=None,
                source=None,
                timed_out_sources=[],
            )
        return SearchMetadata.model_validate(metadata)

    def _warn_if_unpopulated(self, reader_name: str) -> None:
        """Log a WARNING when a reader runs before any population step.

        Makes the previously-silent out-of-order case observable. Only fires when
        no population step has run AND no results exist; a search that ran but
        found nothing sets ``_populated`` and is therefore not flagged.
        """
        if not self._populated and not self.anime_to_urls:
            logger.warning(
                f"{reader_name}() called before any search/add/cache-load populated "
                "results; returning empty list. Ensure a population step "
                "(search_anime/add_anime/load_from_cache) runs first."
            )

    def get_anime_titles(
        self,
        filter_by_query: str | None = None,
        min_score: int | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles, optionally filtered by exact match to query.

        Args:
            min_score: Ignored (kept for API compatibility)
        """
        state = self._visible_state
        if search_results is None:
            self._warn_if_unpopulated("get_anime_titles")
        titles = (
            search_results.get_anime_titles()
            if search_results is not None
            else list(state.anime_to_urls.keys())
        )
        if not filter_by_query:
            return sorted(titles)
        query_lower = filter_by_query.lower()
        return sorted(title for title in titles if query_lower in title.lower())

    def get_anime_titles_with_sources(
        self,
        filter_by_query: str | None = None,
        original_query: str | None = None,
        anilist_results: list | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles with source indicators, ranked by relevance.

        Format: "Anime Title [source1, source2]"
        """
        state = self._visible_state
        if search_results is None:
            self._warn_if_unpopulated("get_anime_titles_with_sources")
        result_items = search_results.results if search_results is not None else None
        titles = (
            [anime.title for anime in result_items]
            if result_items is not None
            else list(state.anime_to_urls.keys())
        )

        if filter_by_query:
            titles = [
                t for t in titles if SearchRepository._matches_filter_query(t, filter_by_query)
            ]

        result = []
        for title in titles:
            source_entries = (
                next((anime.sources for anime in result_items if anime.title == title), ())
                if result_items is not None
                else state.anime_to_urls[title]
            )
            sources = {src for _, src, _ in source_entries if src != "cache"}
            sources_str = ", ".join(sorted(sources)) if sources else "cached"
            result.append((f"{title} [{sources_str}]", title))

        if anilist_results:
            result = [
                item[0]
                for item in self._rank_search_results_with_reference(
                    result, anilist_results[0].title
                )
            ]
        elif original_query and " / " in original_query:
            result = [
                item[0] for item in self._rank_search_results_with_reference(result, original_query)
            ]
        elif original_query:
            result = [item[0] for item in self._rank_search_results(result, original_query)]
        else:
            result = [item[0] for item in sorted(result, key=lambda x: x[1])]

        return result
