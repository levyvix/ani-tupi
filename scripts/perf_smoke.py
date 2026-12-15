#!/usr/bin/env python3
"""Lightweight offline performance smoke benchmarks for ani-tupi hot paths.

The script measures startup/plugin loading, search fan-out (including time to
first partial result and search cache hits), episode loading with slow/fast
sources, and title dedup/normalization. Everything runs in-process with fake
plugins and a temporary HOME, without network, Selenium, mpv or AniList.

Usage:
    python scripts/perf_smoke.py
    python scripts/perf_smoke.py --json
    python scripts/perf_smoke.py --check
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ISOLATED_ENV_KEYS = (
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)
_FAKE_SOURCE_WAIT_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class BenchmarkResult:
    """One measured benchmark with optional diagnostic details."""

    name: str
    duration_ms: float
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "duration_ms": round(self.duration_ms, 3),
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class FakeAnime:
    """Minimal anime metadata accepted by SearchRepository."""

    title: str
    url: str
    source: str
    params: dict[str, Any] | None = None


@dataclass
class FakeSearchPlugin:
    """In-process search plugin optionally gated by a coordination event."""

    name: str
    results: tuple[FakeAnime, ...] = ()
    wait_event: Event | None = None
    wait_timeout_s: float = _FAKE_SOURCE_WAIT_TIMEOUT_SECONDS
    queries: list[str] = field(default_factory=list)

    def search_anime(self, query: str) -> list[FakeAnime]:
        self.queries.append(query)
        if self.wait_event is not None:
            self.wait_event.wait(timeout=self.wait_timeout_s)
        return list(self.results)


@dataclass
class FakeEpisodePlugin:
    """In-process episode plugin optionally coordinated with events."""

    name: str
    episode_count: int = 3
    wait_event: Event | None = None
    signal_event: Event | None = None
    wait_timeout_s: float = _FAKE_SOURCE_WAIT_TIMEOUT_SECONDS
    calls: int = 0

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[Any]:
        self.calls += 1
        if self.wait_event is not None:
            self.wait_event.wait(timeout=self.wait_timeout_s)
        from models.anime import ScrapedEpisodes

        titles = [f"Episódio {index}" for index in range(1, self.episode_count + 1)]
        urls = [
            f"https://{self.name}.example/{index}" for index in range(1, self.episode_count + 1)
        ]
        if self.signal_event is not None:
            self.signal_event.set()
        return [ScrapedEpisodes(titles=titles, urls=urls, source=self.name)]


def elapsed_ms(start: float, end: float | None = None) -> float:
    """Return elapsed milliseconds between two ``perf_counter`` timestamps."""
    finish = time.perf_counter() if end is None else end
    return (finish - start) * 1000.0


def synthetic_titles() -> list[str]:
    """Return a deterministic list of cross-source title variants."""
    titles: list[str] = []
    for index in range(1, 41):
        base = f"Jornada Estelar {index}"
        titles.extend(
            [
                f"{base}: Revolução Dublado",
                f"{base} - Revolucao Legendado",
                f"{base} | Revolução",
                f"  {base.lower()}, temporada {(index % 3) + 1}  ",
                f"{base} 2nd Season Dublado",
            ]
        )
    return titles


@contextmanager
def isolated_environment():
    """Point HOME/XDG paths at a temporary directory for the benchmark run."""
    previous = {key: os.environ.get(key) for key in _ISOLATED_ENV_KEYS}
    with tempfile.TemporaryDirectory(prefix="ani-tupi-perf-") as tmp:
        root = Path(tmp)
        os.environ["HOME"] = str(root)
        for key in _ISOLATED_ENV_KEYS[1:]:
            os.environ[key] = str(root / key.lower())
        try:
            yield root
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


@contextmanager
def isolated_memory_cache():
    """Swap the process cache for a fresh in-memory cache."""
    from utils import cache as cache_module

    previous = cache_module._global_cache
    cache_module._global_cache = cache_module.MemoryCache()
    try:
        yield cache_module._global_cache
    finally:
        cache_module._global_cache = previous


def selenium_loaded() -> bool:
    """Return True when Selenium was imported into this process."""
    return any(name == "selenium" or name.startswith("selenium.") for name in sys.modules)


def run_plugin_load() -> BenchmarkResult:
    """Measure scraper loader import + plugin registration and selenium laziness."""
    start = time.perf_counter()
    from scrapers.loader import discover_plugin_names, load_plugins

    import_ms = elapsed_ms(start)
    names = discover_plugin_names()
    registered: list[Any] = []
    load_start = time.perf_counter()
    load_plugins(registered.append)
    load_ms = elapsed_ms(load_start)
    return BenchmarkResult(
        name="plugin_load",
        duration_ms=import_ms + load_ms,
        details={
            "import_ms": round(import_ms, 3),
            "load_ms": round(load_ms, 3),
            "discovered_plugins": len(names),
            "registered_plugins": len(registered),
            "selenium_imported": selenium_loaded(),
        },
    )


def run_cli_help(timeout: float = 30.0) -> BenchmarkResult:
    """Measure ``python main.py --help`` startup in a child process."""
    start = time.perf_counter()
    completed = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--help"],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    duration = elapsed_ms(start)
    return BenchmarkResult(
        name="cli_help",
        duration_ms=duration,
        details={
            "returncode": completed.returncode,
            "ok": completed.returncode == 0,
        },
    )


def run_search_fanout() -> BenchmarkResult:
    """Measure synthetic search fan-out and time to first partial result.

    The slow fake source stays blocked on ``release_slow`` until the partial
    callback has observed the fast source, making the ordering deterministic.
    """
    from services.repository.search_repository import SearchRepository

    SearchRepository.reset_singleton()
    repo = SearchRepository()
    release_slow = Event()
    fast = FakeSearchPlugin(
        name="fast",
        results=(
            FakeAnime(
                title="Fast Show",
                url="https://fast.example/anime",
                source="fast",
            ),
        ),
    )
    slow = FakeSearchPlugin(
        name="slow",
        results=(
            FakeAnime(
                title="Slow Show",
                url="https://slow.example/anime",
                source="slow",
            ),
        ),
        wait_event=release_slow,
    )
    repo.register(fast)
    repo.register(slow)
    partial_times: list[tuple[float, list[str]]] = []
    started = time.perf_counter()

    def on_partial(titles: list[str], metadata: dict[str, Any]) -> None:
        partial_times.append((elapsed_ms(started), list(titles)))
        if "Fast Show" in titles:
            release_slow.set()

    try:
        with isolated_memory_cache():
            results = repo.search_anime(
                "perf fanout",
                verbose=False,
                on_partial_results=on_partial,
            )
        total_ms = elapsed_ms(started)
        first_titles = partial_times[0][1] if partial_times else []
        first_partial_ms = partial_times[0][0] if partial_times else None
        result_titles = results.get_anime_titles()
        details = {
            "first_partial_ms": (
                round(first_partial_ms, 3) if first_partial_ms is not None else None
            ),
            "first_partial_titles": first_titles,
            "fast_before_slow": "Fast Show" in first_titles and "Slow Show" not in first_titles,
            "completed_sources": list(results.metadata.get("scraper_sources", [])),
            "result_titles": result_titles,
            "result_count": len(result_titles),
        }
        return BenchmarkResult(name="search_fanout", duration_ms=total_ms, details=details)
    finally:
        release_slow.set()
        SearchRepository.reset_singleton()


def run_search_cache() -> BenchmarkResult:
    """Measure a warm search cache hit and confirm plugins are not called again."""
    from services.repository.search_repository import SearchRepository

    SearchRepository.reset_singleton()
    repo = SearchRepository()
    plugin = FakeSearchPlugin(
        name="cache-source",
        results=(
            FakeAnime(
                title="Cached Show",
                url="https://cache.example/anime",
                source="cache-source",
            ),
        ),
    )
    repo.register(plugin)
    try:
        with isolated_memory_cache():
            first_start = time.perf_counter()
            first = repo.search_anime("cached query", verbose=False)
            first_ms = elapsed_ms(first_start)
            calls_after_first = len(plugin.queries)

            hit_start = time.perf_counter()
            second = repo.search_anime("cached query", verbose=False)
            hit_ms = elapsed_ms(hit_start)
            calls_after_hit = len(plugin.queries)

        details = {
            "first_search_ms": round(first_ms, 3),
            "cache_hit": bool(second.metadata.get("cache_hit")),
            "plugin_calls_after_first_search": calls_after_first,
            "plugin_calls_after_cache_hit": calls_after_hit,
            "first_result_count": len(first.get_anime_titles()),
            "cached_result_count": len(second.get_anime_titles()),
        }
        return BenchmarkResult(name="search_cache", duration_ms=hit_ms, details=details)
    finally:
        SearchRepository.reset_singleton()


def run_empty_query_cache() -> BenchmarkResult:
    """Measure how a repeated query with zero results behaves with the cache."""
    from services.repository.search_repository import SearchRepository

    SearchRepository.reset_singleton()
    repo = SearchRepository()
    plugin = FakeSearchPlugin(name="empty-source", results=())
    repo.register(plugin)
    try:
        with isolated_memory_cache():
            repo.search_anime("nothing", verbose=False)
            calls_after_first = len(plugin.queries)

            repeat_start = time.perf_counter()
            second = repo.search_anime("nothing", verbose=False)
            repeat_ms = elapsed_ms(repeat_start)
            calls_after_repeat = len(plugin.queries)

        details = {
            "cache_hit": bool(second.metadata.get("cache_hit")),
            "empty_result_cached": calls_after_repeat == calls_after_first,
            "plugin_calls_after_first_search": calls_after_first,
            "plugin_calls_after_repeat": calls_after_repeat,
            "result_count": len(second.get_anime_titles()),
        }
        return BenchmarkResult(name="search_empty_cache", duration_ms=repeat_ms, details=details)
    finally:
        SearchRepository.reset_singleton()


def run_episode_loading() -> list[BenchmarkResult]:
    """Measure offline episode loading from fast and event-gated fake sources."""
    from services.repository.episode_repository import EpisodeRepository

    EpisodeRepository.reset_singleton()
    repo = EpisodeRepository()
    fast_done = Event()
    fast = FakeEpisodePlugin(name="fast-ep", signal_event=fast_done)
    slow = FakeEpisodePlugin(name="slow-ep", wait_event=fast_done)
    repo.set_sources({"fast-ep": fast, "slow-ep": slow})
    episode_count = fast.episode_count
    try:
        with isolated_memory_cache():
            fast_start = time.perf_counter()
            repo.search_episodes(
                "Perf Single",
                {},
                source_entries=[("https://fast.example/anime", "fast-ep", {})],
            )
            fast_ms = elapsed_ms(fast_start)
            single_episodes = len(repo.get_episode_list("Perf Single"))

            fanout_start = time.perf_counter()
            repo.search_episodes(
                "Perf Fanout",
                {},
                source_entries=[
                    ("https://fast.example/anime", "fast-ep", {}),
                    ("https://slow.example/anime", "slow-ep", {}),
                ],
            )
            fanout_ms = elapsed_ms(fanout_start)
            loaded_episodes = len(repo.get_episode_list("Perf Fanout"))
            sources_loaded = len(repo.get_all_episode_sources("Perf Fanout", 1))
    finally:
        EpisodeRepository.reset_singleton()

    return [
        BenchmarkResult(
            name="episode_single",
            duration_ms=fast_ms,
            details={
                "expected_episodes": episode_count,
                "loaded_episodes": single_episodes,
            },
        ),
        BenchmarkResult(
            name="episode_fanout",
            duration_ms=fanout_ms,
            details={
                "expected_episodes": episode_count,
                "loaded_episodes": loaded_episodes,
                "sources_loaded": sources_loaded,
            },
        ),
    ]


def run_dedup_benchmarks() -> list[BenchmarkResult]:
    """Measure title normalization, signature extraction and repository dedup."""
    from services.repository.search_repository import SearchRepository
    from utils.title_normalization import (
        dedup_signature,
        normalize_title_for_dedup,
    )

    titles = synthetic_titles()
    passes = 10

    normalize_start = time.perf_counter()
    for _ in range(passes):
        for title in titles:
            normalize_title_for_dedup(title)
    normalize_ms = elapsed_ms(normalize_start)

    signature_start = time.perf_counter()
    signatures: set[tuple[Any, ...]] = set()
    for _ in range(passes):
        for title in titles:
            signatures.add(dedup_signature(title))
    signature_ms = elapsed_ms(signature_start)

    SearchRepository.reset_singleton()
    repo = SearchRepository()
    try:
        repo_start = time.perf_counter()
        for index, title in enumerate(titles):
            repo.add_anime(
                title,
                f"https://dedup.example/{index}",
                "synthetic",
            )
        repo_ms = elapsed_ms(repo_start)
        unique_entries = len(repo.anime_to_urls)
    finally:
        SearchRepository.reset_singleton()

    return [
        BenchmarkResult(
            name="title_normalize",
            duration_ms=normalize_ms,
            details={"titles": len(titles), "passes": passes},
        ),
        BenchmarkResult(
            name="dedup_signature",
            duration_ms=signature_ms,
            details={
                "titles": len(titles),
                "passes": passes,
                "unique_signatures": len(signatures),
            },
        ),
        BenchmarkResult(
            name="repository_dedup",
            duration_ms=repo_ms,
            details={
                "input_titles": len(titles),
                "unique_entries": unique_entries,
            },
        ),
    ]


def collect_results() -> list[BenchmarkResult]:
    """Run every offline benchmark and return the ordered results."""
    results: list[BenchmarkResult] = []
    with isolated_environment():
        try:
            results.append(run_plugin_load())
            results.append(run_cli_help())
            results.append(run_search_fanout())
            results.append(run_search_cache())
            results.append(run_empty_query_cache())
            results.extend(run_episode_loading())
            results.extend(run_dedup_benchmarks())
        finally:
            from services import shared_executors

            shared_executors.shutdown_shared_executors(wait=True)
    return results


def validate_invariants(results: list[BenchmarkResult]) -> list[str]:
    """Check functional benchmark invariants (no timing thresholds)."""
    by_name = {result.name: result for result in results}
    violations: list[str] = []

    def details(name: str) -> dict[str, Any] | None:
        result = by_name.get(name)
        if result is None:
            violations.append(f"missing benchmark result: {name}")
            return None
        return result.details

    plugin = details("plugin_load")
    if plugin is not None and plugin.get("selenium_imported") is not False:
        violations.append("selenium was imported during plugin loading")

    cli = details("cli_help")
    if cli is not None and cli.get("ok") is not True:
        violations.append(f"main.py --help failed with returncode {cli.get('returncode')}")

    fanout = details("search_fanout")
    if fanout is not None:
        if fanout.get("first_partial_ms") is None:
            violations.append("search_fanout produced no partial results")
        if fanout.get("fast_before_slow") is not True:
            violations.append("search_fanout fast source did not arrive before slow")
        if fanout.get("result_count") != 2:
            violations.append("search_fanout did not merge both source results")

    cache = details("search_cache")
    if cache is not None:
        if cache.get("cache_hit") is not True:
            violations.append("search_cache second search was not a cache hit")
        if cache.get("plugin_calls_after_cache_hit") != cache.get(
            "plugin_calls_after_first_search"
        ):
            violations.append("search_cache called plugins again on cache hit")
        if cache.get("cached_result_count") != cache.get("first_result_count"):
            violations.append("search_cache changed result count on cache hit")

    empty_cache = details("search_empty_cache")
    if empty_cache is not None and empty_cache.get("result_count") != 0:
        violations.append("search_empty_cache returned unexpected results")

    for name in ("episode_single", "episode_fanout"):
        episode = details(name)
        if episode is not None and episode.get("loaded_episodes") != episode.get(
            "expected_episodes"
        ):
            violations.append(f"{name} loaded wrong number of episodes")
    fanout_episode = by_name.get("episode_fanout")
    if fanout_episode is not None and fanout_episode.details.get("sources_loaded") != 2:
        violations.append("episode_fanout did not load both sources")

    signature = details("dedup_signature")
    if signature is not None and signature.get("unique_signatures", 0) <= 0:
        violations.append("dedup_signature produced no signatures")
    repo_dedup = details("repository_dedup")
    if repo_dedup is not None and repo_dedup.get("unique_entries", 0) <= 0:
        violations.append("repository_dedup merged every synthetic title away")

    return violations


def serialize_results(
    results: list[BenchmarkResult],
    invariant_violations: list[str] | None = None,
) -> str:
    """Render benchmark results as deterministic JSON."""
    payload: dict[str, Any] = {
        "benchmarks": [result.as_dict() for result in results],
    }
    if invariant_violations is not None:
        payload["invariants"] = {
            "ok": not invariant_violations,
            "violations": list(invariant_violations),
        }
    return json.dumps(payload, indent=2, sort_keys=True)


def format_table(results: list[BenchmarkResult]) -> str:
    """Render benchmark results as a readable aligned table."""
    headers = ("Benchmark", "Time (ms)", "Details")
    rows: list[tuple[str, str, str]] = []
    for result in results:
        detail_text = " ".join(f"{key}={value}" for key, value in sorted(result.details.items()))
        rows.append((result.name, f"{result.duration_ms:.3f}", detail_text))
    widths = [
        max(len(headers[column]), *(len(row[column]) for row in rows))
        if rows
        else len(headers[column])
        for column in range(3)
    ]
    lines = [
        "  ".join(header.ljust(widths[column]) for column, header in enumerate(headers)).rstrip(),
        "  ".join("-" * width for width in widths),
    ]
    for row in rows:
        lines.append(
            "  ".join(value.ljust(widths[column]) for column, value in enumerate(row)).rstrip()
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run offline performance smoke benchmarks for ani-tupi."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON instead of a table.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when functional benchmark invariants fail.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    results = collect_results()
    violations = validate_invariants(results) if args.check else None
    if args.json:
        print(serialize_results(results, violations))
    else:
        print(format_table(results))
        if violations is not None:
            if violations:
                print("\nInvariant failures:")
                for violation in violations:
                    print(f"  - {violation}")
            else:
                print("\nInvariants: OK")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
