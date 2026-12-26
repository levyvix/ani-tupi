"""Tests for SearchRepository."""

from concurrent.futures import ThreadPoolExecutor
from random import Random
from string import ascii_lowercase
from threading import Event, Lock
from unittest.mock import Mock, patch

import pytest

from services.anime.search_ranking import rank_anime_results_by_reference
from services.repository.search_repository import SearchRepository
from services.repository.repository import Repository
from models.models import AnimeMetadata
from models.models import AniListSearchResult
from utils.logging import _base_logger


class MockPlugin:
    """Mock scraper plugin for testing."""

    def __init__(self, name: str, results: list[AnimeMetadata] | None = None):
        self.name = name
        self.results = results or []

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        """Return results using the scraper contract."""
        return [
            AnimeMetadata(
                title=anime.title,
                url=anime.url,
                source=self.name,
                params=anime.params,
            )
            for anime in self.results
        ]


class TestSearchRepository:
    """Test SearchRepository functionality."""

    def setup_method(self):
        """Reset singleton before each test."""
        Repository.reset_singleton()

    def teardown_method(self):
        """Clean up after each test."""
        SearchRepository.reset_singleton()
        Repository.reset_singleton()

    def test_singleton_pattern(self):
        """SearchRepository should be a singleton."""
        repo1 = SearchRepository()
        repo2 = SearchRepository()
        assert repo1 is repo2

    def test_register_plugin(self):
        """Register plugin."""
        repo = SearchRepository()
        plugin = Mock()
        plugin.name = "animefire"
        repo.register(plugin)

        assert "animefire" in repo.get_active_sources()

    def test_get_active_sources_sorted(self):
        """Active sources should be sorted."""
        repo = SearchRepository()
        for name in ["zeta", "anime", "beta"]:
            plugin = Mock()
            plugin.name = name
            repo.register(plugin)

        sources = repo.get_active_sources()
        assert sources == ["anime", "beta", "zeta"]

    def test_add_anime_basic(self):
        """Add single anime."""
        repo = SearchRepository()
        repo.add_anime("Jujutsu Kaisen", "http://example.com", "animefire", {})

        assert "Jujutsu Kaisen" in repo.anime_to_urls
        assert len(repo.anime_to_urls["Jujutsu Kaisen"]) == 1

    def test_add_anime_params_default_dict(self):
        """add_anime should default params to empty dict."""
        repo = SearchRepository()
        repo.add_anime("Anime Title", "http://url.com", "source", None)

        _, _, params = repo.anime_to_urls["Anime Title"][0]
        assert params == {}

    def test_add_anime_ignores_titles_without_alphanumeric_content(self):
        """Invalid scraper titles should not enter the search repository."""
        repo = SearchRepository()

        repo.add_anime("—", "http://url.com", "source", {})

        assert repo.anime_to_urls == {}
        assert repo.norm_titles == {}

    def test_build_search_results_supports_unicode_titles(self):
        """Unicode-only titles must not produce an empty normalized title."""
        repo = SearchRepository()
        title = "为什么老师会在这里"

        repo.add_anime(title, "http://url.com", "otakulogia", {})

        results = repo._build_search_results("hell")

        assert results.results[0].normalized_title == title.lower()
        assert repo.get_anime_titles_with_sources(filter_by_query="hell") == []

    def test_add_anime_deduplication_by_normalized_title(self):
        """Same anime with different title formats should be deduplicated."""
        repo = SearchRepository()

        # Add same anime with different separators
        repo.add_anime("Jujutsu Kaisen: Season 2", "http://url1.com", "source1", {})
        repo.add_anime("Jujutsu Kaisen - Season 2", "http://url2.com", "source2", {})

        # Should have only 1 title (first one added)
        assert len(repo.anime_to_urls) == 1

        # Should have both sources
        title = list(repo.anime_to_urls.keys())[0]
        assert len(repo.anime_to_urls[title]) == 2

    def test_add_anime_compact_key_fallback_merges_split_join_variation(self):
        """Compact fallback should merge split/join token variants safely."""
        repo = SearchRepository()

        repo.add_anime("aaa b b cc", "http://url1.com", "source1", {})
        repo.add_anime("aaa bb cc", "http://url2.com", "source2", {})

        assert len(repo.anime_to_urls) == 1
        title = list(repo.anime_to_urls.keys())[0]
        assert len(repo.anime_to_urls[title]) == 2

    def test_add_anime_compact_key_does_not_merge_incompatible_language(self):
        """Compact fallback should not merge dubbed and subtitled variants."""
        repo = SearchRepository()

        repo.add_anime("aaa b b cc dublado", "http://url1.com", "source1", {})
        repo.add_anime("aaa bb cc legendado", "http://url2.com", "source2", {})

        assert len(repo.anime_to_urls) == 2

    def test_add_anime_compact_key_does_not_merge_different_season_markers(self):
        """Compact fallback should not merge when detected season markers differ."""
        repo = SearchRepository()

        repo.add_anime("aaa b b cc season 2", "http://url1.com", "source1", {})
        repo.add_anime("aaa bb cc season 3", "http://url2.com", "source2", {})

        assert len(repo.anime_to_urls) == 2

    def test_add_anime_exact_match_behavior_unchanged(self):
        """Exact normalized equality should still merge without fallback."""
        repo = SearchRepository()

        repo.add_anime("Anime A: Title", "http://url1.com", "source1", {})
        repo.add_anime("Anime A - Title", "http://url2.com", "source2", {})

        assert len(repo.anime_to_urls) == 1
        title = list(repo.anime_to_urls.keys())[0]
        assert len(repo.anime_to_urls[title]) == 2

    def test_fuzzy_index_reduces_comparisons_for_distinct_titles(self, monkeypatch):
        """Candidate index keeps fuzzy comparisons far below quadratic."""
        import utils.title_normalization as title_normalization
        from services.repository import search_repository

        original_ratio = title_normalization.fuzz.ratio
        original_merge = search_repository.signatures_merge
        ratio_calls = 0
        merge_calls = 0

        def counting_ratio(left, right):
            nonlocal ratio_calls
            ratio_calls += 1
            return original_ratio(left, right)

        def counting_merge(left, right):
            nonlocal merge_calls
            merge_calls += 1
            return original_merge(left, right)

        monkeypatch.setattr(title_normalization.fuzz, "ratio", counting_ratio)
        monkeypatch.setattr(search_repository, "signatures_merge", counting_merge)

        rng = Random(237)
        titles = ["".join(rng.choices(ascii_lowercase, k=rng.randint(8, 24))) for _ in range(200)]
        repo = SearchRepository()
        for index, title in enumerate(titles):
            repo.add_anime(title, f"http://url{index}.com", f"source{index}", {})

        assert len(repo.anime_to_urls) == len(titles)
        quadratic = len(titles) * (len(titles) - 1) // 2
        assert merge_calls <= len(titles) // 2
        assert ratio_calls <= len(titles) // 10
        assert merge_calls < quadratic

    def test_fuzzy_index_only_probes_same_prerequisite_bucket(self, monkeypatch):
        """Season, language and digit tokens isolate fuzzy candidate buckets."""
        from services.repository import search_repository

        original_merge = search_repository.signatures_merge
        merge_calls = 0

        def counting_merge(left, right):
            nonlocal merge_calls
            merge_calls += 1
            return original_merge(left, right)

        monkeypatch.setattr(search_repository, "signatures_merge", counting_merge)

        repo = SearchRepository()
        repo.add_anime("Otome Kaijuu Caramelise 100 Dublado", "http://url1.com", "s1", {})
        repo.add_anime("Otome Kaijuu Carameliser 200 Dublado", "http://url2.com", "s2", {})
        repo.add_anime("Otome Kaijuu Carameliser 100 Dublado 2", "http://url3.com", "s3", {})
        repo.add_anime("Otome Kaijuu Carameliser 100 Legendado", "http://url4.com", "s4", {})

        assert len(repo.anime_to_urls) == 4
        assert merge_calls == 0

    def test_fuzzy_merge_keeps_first_inserted_title(self):
        """Index ordering must preserve first-match behavior from a linear scan."""
        repo = SearchRepository()
        repo.add_anime("Otome Kaijuu Caramelise", "http://url1.com", "otakulogia", {})
        repo.add_anime("Otome Kaijuu Carameliser", "http://url2.com", "animefire", {})

        assert list(repo.anime_to_urls) == ["Otome Kaijuu Caramelise"]
        assert len(repo.anime_to_urls["Otome Kaijuu Caramelise"]) == 2

    def test_add_anime_multi_source_aggregation_unchanged(self):
        """Deduped title should still aggregate all source entries."""
        repo = SearchRepository()

        repo.add_anime("Anime A: Title", "http://url1.com", "source1", {})
        repo.add_anime("Anime A - Title", "http://url2.com", "source2", {})
        repo.add_anime("Anime A | Title", "http://url3.com", "source3", {})

        assert len(repo.anime_to_urls) == 1
        title = list(repo.anime_to_urls.keys())[0]
        aggregated_sources = {source for _, source, _ in repo.anime_to_urls[title]}
        assert aggregated_sources == {"source1", "source2", "source3"}

    def test_clear_search_results(self):
        """clear_search_results should clear data but keep sources."""
        repo = SearchRepository()
        plugin = Mock()
        plugin.name = "animefire"
        repo.register(plugin)

        repo.add_anime("Anime 1", "http://url.com", "animefire", {})
        repo.clear_search_results()

        assert len(repo.anime_to_urls) == 0
        assert "animefire" in repo.get_active_sources()

    def test_get_anime_titles(self):
        """Get all anime titles."""
        repo = SearchRepository()
        repo.add_anime("Anime A", "http://url1.com", "source1", {})
        repo.add_anime("Anime B", "http://url2.com", "source2", {})
        repo.add_anime("Anime C", "http://url3.com", "source3", {})

        titles = repo.get_anime_titles()
        assert sorted(titles) == ["Anime A", "Anime B", "Anime C"]

    def test_get_anime_titles_filtered(self):
        """Get anime titles filtered by query."""
        repo = SearchRepository()
        repo.add_anime("Jujutsu Kaisen", "http://url1.com", "source1", {})
        repo.add_anime("Jujutsu Kaisen 2", "http://url2.com", "source2", {})
        repo.add_anime("Dan Da Dan", "http://url3.com", "source3", {})

        filtered = repo.get_anime_titles(filter_by_query="Jujutsu")
        assert "Jujutsu Kaisen" in filtered
        assert "Jujutsu Kaisen 2" in filtered
        assert "Dan Da Dan" not in filtered

    def test_get_anime_titles_with_sources(self):
        """Get anime titles with source indicators."""
        repo = SearchRepository()
        repo.add_anime("Jujutsu Kaisen", "http://url1.com", "animefire", {})
        repo.add_anime("Jujutsu Kaisen", "http://url2.com", "anitube", {})

        titles = repo.get_anime_titles_with_sources()
        # Should contain one entry with both sources
        assert len(titles) == 1
        assert "[animefire, anitube]" in titles[0] or "[anitube, animefire]" in titles[0]

    def test_get_anime_titles_with_sources_matches_compact_filter(self):
        """Compact title variants should survive filter_by_query."""
        repo = SearchRepository()
        repo.add_anime("Himekishi wa Barbaroi no Yome", "http://url1.com", "animefire", {})
        repo.add_anime("Himegoto", "http://url2.com", "anitube", {})

        titles = repo.get_anime_titles_with_sources(filter_by_query="hime kishi")

        assert titles == ["Himekishi wa Barbaroi no Yome [animefire]"]

    def test_get_anime_titles_with_sources_ranks_closest_match_first(self):
        """The closest title match should be listed first."""
        repo = SearchRepository()

        repo.add_anime("gorilla no kami", "http://url0.com", "animesdigital", {})
        repo.add_anime(
            "class de 2 banme ni kawaii onnanoko to tomodachi ni natta",
            "http://url1.com",
            "animefire",
            {},
        )
        repo.add_anime("classroom of the elite", "http://url2.com", "anitube", {})
        repo.add_anime("classroom crisis", "http://url3.com", "sushianimes", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="Class de 2-banme ni Kawaii Onnanoko to Tomodachi ni Natta"
        )

        assert titles[0].startswith("class de 2 banme ni kawaii onnanoko to tomodachi ni natta")

    def test_get_anime_titles_with_sources_prefers_query_prefix_over_reordered_terms(self):
        """Prefix matches should outrank same-term reorderings."""
        repo = SearchRepository()

        repo.add_anime("gorilla no kami", "http://url1.com", "animesdigital", {})
        repo.add_anime("kami no shizuku", "http://url2.com", "animefire", {})

        titles = repo.get_anime_titles_with_sources(original_query="kami no")

        assert titles[0].startswith("kami no shizuku")

    def test_get_anime_titles_with_sources_uses_canonical_anilist_title(self):
        """Translated AniList titles should still rank by the canonical anime name."""
        repo = SearchRepository()

        repo.add_anime("gorilla no kami", "http://url1.com", "animesdigital", {})
        repo.add_anime("kami no shizuku", "http://url2.com", "animefire", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="Kami no Shizuku / The Drops of God"
        )

        assert titles[0].startswith("kami no shizuku")

    def test_get_anime_titles_with_sources_prefers_anilist_reference_when_provided(self):
        """AniList reference should drive ranking when available."""
        repo = SearchRepository()

        repo.add_anime("gorilla no kami", "http://url1.com", "animesdigital", {})
        repo.add_anime("kami no shizuku", "http://url2.com", "animefire", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="kami no",
            anilist_results=[
                AniListSearchResult(
                    anilist_id=1, score=100, title="Kami no Shizuku / The Drops of God"
                )
            ],
        )

        assert titles[0].startswith("kami no shizuku")

    def test_get_anime_titles_with_sources_ignores_dublado_as_match(self):
        """Language markers should not outrank the canonical title."""
        repo = SearchRepository()

        repo.add_anime("dr stone science future part 3", "http://url1.com", "animefire", {})
        repo.add_anime(
            "dr stone science future part 3 dublado", "http://url2.com", "animesdigital", {}
        )

        titles = repo.get_anime_titles_with_sources(
            original_query="Dr. STONE: SCIENCE FUTURE Part 3",
            anilist_results=[
                AniListSearchResult(
                    anilist_id=2,
                    score=100,
                    title="Dr. STONE: SCIENCE FUTURE Part 3 / Dr. STONE SCIENCE FUTURE Cour 3",
                )
            ],
        )

        assert titles[0].startswith("dr stone science future part 3 [animefire]")

    def test_get_anime_titles_with_sources_prefers_longer_specific_title(self):
        """Short prefix-only titles should not outrank specific long matches."""
        repo = SearchRepository()

        repo.add_anime("dr stone", "http://url1.com", "sushianimes", {})
        repo.add_anime("dr stone science future part 3", "http://url2.com", "animefire", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="Dr. STONE: SCIENCE FUTURE Part 3",
            anilist_results=[
                AniListSearchResult(
                    anilist_id=2,
                    score=100,
                    title="Dr. STONE: SCIENCE FUTURE Part 3 / Dr. STONE SCIENCE FUTURE Cour 3",
                )
            ],
        )

        assert titles[0].startswith("dr stone science future part 3")

    def test_get_anime_titles_with_sources_prefers_numeric_suffix_match(self):
        """A title with the matching numeric suffix should rank first."""
        repo = SearchRepository()

        repo.add_anime("kami no shizuku", "http://url1.com", "animefire", {})
        repo.add_anime("kami no shizuku 2", "http://url2.com", "animesdigital", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="Kami no Shizuku 2 / The Drops of God 2"
        )

        assert titles[0].startswith("kami no shizuku 2")

    def test_get_anime_titles_with_sources_prefers_numeric_suffix_over_base_title(self):
        """The numbered variant should outrank the base title when the query includes 2."""
        repo = SearchRepository()

        repo.add_anime("kami no shizuku", "http://url1.com", "animefire", {})
        repo.add_anime("kami no shizuku 2", "http://url2.com", "animesdigital", {})

        titles = repo.get_anime_titles_with_sources(
            original_query="Kami no Shizuku 2",
            anilist_results=[
                AniListSearchResult(
                    anilist_id=1, score=100, title="Kami no Shizuku 2 / The Drops of God 2"
                )
            ],
        )

        assert titles[0].startswith("kami no shizuku 2")

    def test_get_anime_titles_with_sources_prefers_roman_season_match(self):
        """Roman season numerals should match the AniList season wording."""
        repo = SearchRepository()

        repo.add_anime(
            "Tensei shitara Slime Datta Ken 2nd Season Dublado",
            "http://url1.com",
            "animesdigital",
            {},
        )
        repo.add_anime(
            "Tensei shitara Ken deshita II",
            "http://url2.com",
            "otakulogia",
            {},
        )

        titles = repo.get_anime_titles_with_sources(
            anilist_results=[
                AniListSearchResult(
                    anilist_id=1,
                    score=100,
                    title="Tensei Shitara Ken Deshita 2nd Season / Reincarnated as a Sword Season 2",
                )
            ]
        )

        assert titles[0].startswith("Tensei shitara Ken deshita II")

    def test_reference_ranking_puts_roman_season_title_before_fuzzy_match(self):
        """A title using II should outrank a longer unrelated prefix match."""
        titles = [
            "Tensei shitara Slime Datta Ken 2nd Season Dublado [animesdigital, anitube]",
            "Tensei shitara Ken deshita II [otakulogia, animesdigital, anitube]",
            "Tensei shitara Slime Datta Ken 2nd Season Part 2 [animesdigital, anitube]",
        ]

        ranked = rank_anime_results_by_reference(
            titles, "Tensei Shitara Ken Deshita 2nd Season / Reincarnated as a Sword Season 2"
        )

        assert ranked[0].startswith("Tensei shitara Ken deshita II")

    def test_get_anime_titles_with_sources_uses_stable_tie_breaking(self):
        """Equal scores should sort deterministically."""
        repo = SearchRepository()

        repo.add_anime("Anime One", "http://url1.com", "animefire", {})
        repo.add_anime("Anime Two", "http://url2.com", "anitube", {})

        titles = repo.get_anime_titles_with_sources(original_query="Anime")

        assert titles == sorted(titles)

    def test_normalize_for_filter(self):
        """Normalize text for filtering."""
        repo = SearchRepository()

        # Should remove punctuation and normalize case
        result = repo._normalize_for_filter("Jujutsu--Kaisen: Season 2!")
        assert result == "jujutsu kaisen season 2"

    def test_build_search_results(self):
        """Build immutable SearchResults."""
        repo = SearchRepository()
        repo.add_anime("Anime A", "http://url1.com", "source1", {"key": "value"})

        results = repo._build_search_results("query")

        assert results.query == "query"
        assert len(results.results) == 1
        assert results.results[0].title == "Anime A"

    def test_concurrent_searches_return_isolated_snapshots_and_legacy_view(self):
        repo = SearchRepository()
        alpha_started = Event()
        beta_started = Event()
        release_alpha = Event()
        release_beta = Event()

        class InterleavedPlugin:
            name = "interleaved"

            def search_anime(self, query: str) -> list[AnimeMetadata]:
                started, release, title = (
                    (alpha_started, release_alpha, "Alpha Anime")
                    if query == "alpha"
                    else (beta_started, release_beta, "Beta Anime")
                )
                started.set()
                assert release.wait(timeout=5)
                return [
                    AnimeMetadata(
                        title=title,
                        url=f"https://example.test/{query}",
                        source=self.name,
                    )
                ]

        repo.register(InterleavedPlugin())
        with patch.object(repo, "_try_cache", return_value=(None, 0)):
            with ThreadPoolExecutor(max_workers=2) as executor:
                alpha = executor.submit(repo.search_anime, "alpha", False)
                beta = executor.submit(repo.search_anime, "beta", False)
                assert alpha_started.wait(timeout=5)
                assert beta_started.wait(timeout=5)

                release_alpha.set()
                alpha_results = alpha.result(timeout=5)
                assert repo.get_anime_titles() == ["Alpha Anime"]

                release_beta.set()
                beta_results = beta.result(timeout=5)

        assert alpha_results.get_anime_titles() == ["Alpha Anime"]
        assert alpha_results.get_sources_for_title("Alpha Anime") == [
            ("https://example.test/alpha", "interleaved", {})
        ]
        assert beta_results.get_anime_titles() == ["Beta Anime"]
        assert beta_results.get_sources_for_title("Beta Anime") == [
            ("https://example.test/beta", "interleaved", {})
        ]
        assert repo.get_anime_titles() == ["Beta Anime"]

    def test_two_concurrent_searches_run_all_sources_with_default_sized_pool(self, monkeypatch):
        """Two concurrent searches can fill the default shared pool without queueing."""
        from models.config import default_search_max_workers
        from services import shared_executors

        workers = default_search_max_workers(4)
        assert workers >= 16
        monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", workers)

        repo = SearchRepository()
        total_sources = workers // 2
        all_started = Event()
        lock = Lock()
        started_count = 0

        class BarrierPlugin:
            def __init__(self, name: str):
                self.name = name

            def search_anime(self, query: str) -> list[AnimeMetadata]:
                nonlocal started_count
                with lock:
                    started_count += 1
                    if started_count >= workers:
                        all_started.set()
                if not all_started.wait(timeout=1):
                    raise AssertionError("source tasks did not run concurrently")
                return [
                    AnimeMetadata(
                        title=f"{query} {self.name}",
                        url=f"https://example.test/{query}/{self.name}",
                        source=self.name,
                    )
                ]

        for index in range(total_sources):
            repo.register(BarrierPlugin(f"source-{index}"))

        with (
            patch.object(repo, "_try_cache", return_value=(None, 0)),
            patch.object(repo, "_save_cache"),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            alpha = executor.submit(repo.search_anime, "alpha", False)
            beta = executor.submit(repo.search_anime, "beta", False)
            alpha_results = alpha.result(timeout=5)
            beta_results = beta.result(timeout=5)

        assert len(alpha_results.get_anime_titles()) == total_sources
        assert len(beta_results.get_anime_titles()) == total_sources
        assert alpha_results.metadata["timed_out_sources"] == []
        assert beta_results.metadata["timed_out_sources"] == []

    def test_manual_clear_and_add_do_not_change_active_search_state(self):
        repo = SearchRepository()
        started = Event()
        release = Event()

        class BlockingPlugin:
            name = "blocking"

            def search_anime(self, _query: str) -> list[AnimeMetadata]:
                started.set()
                assert release.wait(timeout=5)
                return [
                    AnimeMetadata(
                        title="Scraped Anime",
                        url="https://example.test/scraped",
                        source=self.name,
                    )
                ]

        repo.register(BlockingPlugin())
        with patch.object(repo, "_try_cache", return_value=(None, 0)):
            with ThreadPoolExecutor(max_workers=1) as executor:
                search = executor.submit(repo.search_anime, "scraped", False)
                assert started.wait(timeout=5)
                repo.clear_search_results()
                repo.add_anime("Manual Anime", "https://example.test/manual", "manual")
                assert repo.get_anime_titles() == ["Manual Anime"]
                release.set()
                result = search.result(timeout=5)

        assert result.get_anime_titles() == ["Scraped Anime"]
        assert "Manual Anime" not in result.get_anime_titles()
        assert repo.get_anime_titles() == ["Scraped Anime"]

    def test_search_results_include_invocation_metadata_for_scraper_and_cache(self):
        repo = SearchRepository()
        plugin = MockPlugin(
            "source",
            [
                AnimeMetadata(
                    title="Scraped Anime", url="https://example.test/scraped", source="source"
                )
            ],
        )
        repo.register(plugin)

        with patch.object(repo, "_try_cache", return_value=(None, 2)):
            scraper_results = repo.search_anime("Scraped Anime", verbose=False)

        scraper_metadata = repo.get_search_metadata(search_results=scraper_results)
        assert scraper_results.metadata["source"] == "scraper"
        assert scraper_results.metadata["original_query"] == "Scraped Anime"
        assert scraper_metadata.used_query == "Scraped Anime"
        assert scraper_metadata.scraper_sources == ["source"]

        cached_payload = {
            "Cached Anime": [("https://example.test/cached", "source", {"cached": True})]
        }
        with patch.object(repo, "_try_cache", return_value=(cached_payload, 1)):
            cache_results = repo.search_anime("Cached Anime", verbose=False)

        cache_metadata = repo.get_search_metadata(search_results=cache_results)
        assert cache_results.get_anime_titles() == ["Cached Anime"]
        assert cache_results.get_sources_for_title("Cached Anime") == [
            ("https://example.test/cached", "source", {"cached": True})
        ]
        assert cache_results.metadata["source"] == "cache"
        assert cache_results.metadata["cache_hit"] is True
        assert cache_metadata.original_query == "Cached Anime"
        assert scraper_results.get_anime_titles() == ["Scraped Anime"]

    def test_cached_search_does_not_change_an_in_progress_scraper_snapshot(self):
        repo = SearchRepository()
        started = Event()
        release = Event()

        class BlockingPlugin:
            name = "source"

            def search_anime(self, _query: str) -> list[AnimeMetadata]:
                started.set()
                assert release.wait(timeout=5)
                return [
                    AnimeMetadata(
                        title="Slow Anime",
                        url="https://example.test/slow",
                        source=self.name,
                    )
                ]

        repo.register(BlockingPlugin())
        with patch.object(
            repo,
            "_try_cache",
            side_effect=[
                (None, 0),
                ({"Cached Anime": [("https://example.test/cached", "source", {})]}, 1),
            ],
        ):
            with ThreadPoolExecutor(max_workers=1) as executor:
                slow = executor.submit(repo.search_anime, "Slow Anime", False)
                assert started.wait(timeout=5)
                cached = repo.search_anime("Cached Anime", False)
                assert cached.get_anime_titles() == ["Cached Anime"]
                assert repo.get_anime_titles() == ["Cached Anime"]
                release.set()
                slow_results = slow.result(timeout=5)

        assert slow_results.get_anime_titles() == ["Slow Anime"]
        assert cached.get_anime_titles() == ["Cached Anime"]
        assert repo.get_anime_titles() == ["Slow Anime"]

    def test_episode_selection_uses_the_selected_search_snapshot(self):
        repository = Repository()
        loaded_sources: list[str] = []

        class SourcePlugin:
            def __init__(self, name: str):
                self.name = name

            def search_anime(self, query: str) -> list[AnimeMetadata]:
                if query != self.name:
                    return []
                return [
                    AnimeMetadata(
                        title="Shared Anime",
                        url=f"https://example.test/{self.name}",
                        source=self.name,
                    )
                ]

            def search_episodes(self, _title: str, url: str, _params: dict | None):
                loaded_sources.append(self.name)
                return [
                    type(
                        "Episodes",
                        (),
                        {
                            "titles": ["Episode 1"],
                            "urls": [f"{url}/episode-1"],
                            "source": self.name,
                            "season": 1,
                        },
                    )()
                ]

        repository.register(SourcePlugin("alpha"))
        repository.register(SourcePlugin("beta"))
        with patch.object(repository._search_repo, "_try_cache", return_value=(None, 0)):
            selected_results = repository.search_anime("alpha", verbose=False)
            repository.search_anime("beta", verbose=False)

        repository.search_episodes("Shared Anime", search_results=selected_results)

        assert loaded_sources == ["alpha"]
        assert repository.get_all_episode_sources("Shared Anime", 1) == [
            ("https://example.test/alpha/episode-1", "alpha")
        ]

        # Legacy callers remain bound to the published latest search.
        repository._episode_repo.clear_episode_state("Shared Anime")
        repository.search_episodes("Shared Anime")
        assert loaded_sources == ["alpha", "beta"]

    @patch("services.repository.search_repository.logger")
    def test_search_anime_no_plugins(self, mock_logger):
        """search_anime should log error when no plugins registered."""
        repo = SearchRepository()
        results = repo.search_anime("test", verbose=False)

        assert len(results.results) == 0

    @patch("services.repository.search_repository.logger")
    def test_search_anime_with_word_limit(self, mock_logger):
        """search_anime_with_word_limit should limit words in search."""
        repo = SearchRepository()

        # Add mock plugin
        plugin = Mock()
        plugin.name = "test_source"
        plugin.search_anime = Mock()
        repo.register(plugin)

        # Test with 2 word limit on 3 word query
        results = repo.search_anime_with_word_limit("One Two Three", word_limit=2, verbose=False)

        assert results.query == "One Two Three"
        metadata = repo.get_search_metadata()
        assert metadata.used_query == "One Two"
        assert metadata.used_words == 2

    def test_get_search_metadata_empty(self):
        """get_search_metadata returns empty when no search performed."""
        repo = SearchRepository()
        metadata = repo.get_search_metadata()

        assert metadata.original_query is None
        assert metadata.used_query is None

    def test_reset_singleton(self):
        """reset_singleton should clear instance."""
        repo1 = SearchRepository()
        repo1.add_anime("Test", "http://url.com", "source", {})

        SearchRepository.reset_singleton()
        repo2 = SearchRepository()

        assert len(repo2.anime_to_urls) == 0
        assert repo1 is not repo2


class TestPopulationOrderingGuard:
    """Tests for the _populated flag / out-of-order reader warning (M5)."""

    def setup_method(self):
        SearchRepository.reset_singleton()

    def teardown_method(self):
        SearchRepository.reset_singleton()

    @pytest.fixture
    def warnings(self):
        """Capture loguru WARNING+ messages emitted during the test."""
        captured: list[str] = []
        sink_id = _base_logger.add(
            lambda message: captured.append(message.record["message"]),
            level="WARNING",
        )
        yield captured
        _base_logger.remove(sink_id)

    def test_reader_before_population_warns_and_returns_empty(self, warnings):
        """Fresh repo: reading before any search/add logs a warning, returns []."""
        repo = SearchRepository()
        repo.clear_search_results()

        result = repo.get_anime_titles()

        assert result == []
        assert any("get_anime_titles() called before" in w for w in warnings)

    def test_reader_with_sources_before_population_warns(self, warnings):
        """The with-sources reader also warns when called out of order."""
        repo = SearchRepository()
        repo.clear_search_results()

        result = repo.get_anime_titles_with_sources()

        assert result == []
        assert any("get_anime_titles_with_sources() called before" in w for w in warnings)

    def test_search_that_found_nothing_does_not_warn(self, warnings):
        """A search that ran but returned no results must NOT warn (ordering ok)."""
        repo = SearchRepository()
        # Plugin whose search_anime adds nothing -> zero results, but search ran.
        plugin = Mock()
        plugin.name = "empty_source"
        plugin.search_anime = Mock(return_value=[])
        repo.register(plugin)

        results = repo.search_anime("nonexistent anime", verbose=False)
        assert len(results.results) == 0

        titles = repo.get_anime_titles()
        assert titles == []
        assert not any("called before" in w for w in warnings)

    def test_normal_populate_then_read_no_warning(self, warnings):
        """Happy path: populate via add_anime then read -> correct titles, no warning."""
        repo = SearchRepository()
        repo.clear_search_results()
        repo.add_anime("Cowboy Bebop", "http://example.com/cb", "source_a", {})

        titles = repo.get_anime_titles()

        assert titles == ["Cowboy Bebop"]
        assert not any("called before" in w for w in warnings)

    def test_clear_resets_populated_flag(self, warnings):
        """After a clear following population, a reader warns again."""
        repo = SearchRepository()
        repo.add_anime("Trigun", "http://example.com/tg", "source_a", {})
        assert repo.get_anime_titles() == ["Trigun"]

        repo.clear_search_results()
        assert repo.get_anime_titles() == []
        assert any("called before" in w for w in warnings)
