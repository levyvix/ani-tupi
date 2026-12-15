"""Tests for EpisodeRepository class."""

import time
from threading import Event

import pytest
from models.config import settings
from models.models import ScrapedEpisodes
from scrapers.core.search_deadline import current_search_deadline, sleep_with_search_deadline
from services import shared_executors
from services.repository.episode_repository import EpisodeRepository


@pytest.fixture
def episode_repo():
    """Create a fresh episode repository for each test."""
    EpisodeRepository.reset_singleton()
    return EpisodeRepository()


class TestEpisodeRepository:
    """Test EpisodeRepository class."""

    def test_singleton_pattern(self):
        """EpisodeRepository should be a singleton."""
        repo1 = EpisodeRepository()
        repo2 = EpisodeRepository()
        assert repo1 is repo2

    def test_add_episode_list_single(self, episode_repo):
        """Should add episode list for an anime."""
        titles = ["Episode 1", "Episode 2", "Episode 3"]
        urls = ["http://ep1.com", "http://ep2.com", "http://ep3.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        # Should store without raising error (normalized to episode numbers)
        assert episode_repo.get_episode_list("Naruto") == [1, 2, 3]

    def test_add_episode_list_discards_zero_episode(self, episode_repo):
        """Should ignore invalid episode zero without shifting valid URLs."""
        titles = ["Episode 0", "Episode 1", "Episode 2"]
        urls = ["http://ep0.com", "http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Yomi no Tsugai", titles, urls, "animefire")

        assert episode_repo.get_episode_list("Yomi no Tsugai") == [1, 2]
        assert episode_repo.get_all_episode_sources("Yomi no Tsugai", 2) == [
            ("http://ep2.com", "animefire")
        ]

    def test_add_episode_list_validation(self, episode_repo):
        """Should validate that titles and urls have same length."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com"]  # Mismatch!

        with pytest.raises(ValueError):
            episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

    def test_get_episode_list_empty(self, episode_repo):
        """Should return empty list for anime with no episodes."""
        result = episode_repo.get_episode_list("NonExistent")
        assert result == []

    def test_get_episode_list_multiple_sources(self, episode_repo):
        """Should return longest episode list when multiple sources exist."""
        titles1 = ["Ep1", "Ep2"]
        urls1 = ["http://1.com", "http://2.com"]
        titles2 = ["Ep1", "Ep2", "Ep3", "Ep4"]
        urls2 = ["http://1.com", "http://2.com", "http://3.com", "http://4.com"]

        episode_repo.add_episode_list("Naruto", titles1, urls1, "source1")
        episode_repo.add_episode_list("Naruto", titles2, urls2, "source2")

        result = episode_repo.get_episode_list("Naruto")
        assert result == [1, 2, 3, 4]  # Returns longest list

    def test_get_episode_url_by_index(self, episode_repo):
        """Should get episode URL by 0-indexed position."""
        titles = ["Episode 1", "Episode 2", "Episode 3"]
        urls = ["http://ep1.com", "http://ep2.com", "http://ep3.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        assert episode_repo.get_episode_url_and_source("Naruto", 1)[0] == "http://ep1.com"
        assert episode_repo.get_episode_url_and_source("Naruto", 2)[0] == "http://ep2.com"
        assert episode_repo.get_episode_url_and_source("Naruto", 3)[0] == "http://ep3.com"

    def test_get_episode_url_out_of_range(self, episode_repo):
        """Should return None for out-of-range episode index."""
        titles = ["Episode 1"]
        urls = ["http://ep1.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        assert episode_repo.get_episode_url_and_source("Naruto", 10) is None

    def test_get_episode_url_and_source(self, episode_repo):
        """Should return URL and source for 1-indexed episode number."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        result = episode_repo.get_episode_url_and_source("Naruto", 1)
        assert result == ("http://ep1.com", "animefire")

        result = episode_repo.get_episode_url_and_source("Naruto", 2)
        assert result == ("http://ep2.com", "animefire")

    def test_get_episode_url_and_source_invalid(self, episode_repo):
        """Should return None for invalid episode numbers."""
        titles = ["Episode 1"]
        urls = ["http://ep1.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        assert episode_repo.get_episode_url_and_source("Naruto", 0) is None
        assert episode_repo.get_episode_url_and_source("Naruto", 10) is None

    def test_save_episode_state(self, episode_repo):
        """Should save episode state for source switching."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "source1")

        state = episode_repo.save_episode_state("Naruto")

        assert "urls" in state
        assert "numbers" in state
        assert state["numbers"] == [[1, 2]]
        assert len(state["urls"]) == 1

    def test_restore_episode_state(self, episode_repo):
        """Should restore previously saved episode state."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "source1")
        state = episode_repo.save_episode_state("Naruto")

        # Clear and restore
        episode_repo.clear_episode_state("Naruto")
        assert episode_repo.get_episode_list("Naruto") == []

        episode_repo.restore_episode_state("Naruto", state)
        assert episode_repo.get_episode_list("Naruto") == [1, 2]

    def test_load_from_cache(self, episode_repo):
        """Should load episode data from cache."""
        cache_data = {
            "episode_urls": ["http://ep1.com", "http://ep2.com", "http://ep3.com"],
            "episode_count": 3,
        }

        episode_repo.load_from_cache("Naruto", cache_data)

        episode_list = episode_repo.get_episode_list("Naruto")
        # Should generate sequential episode numbers (1-indexed)
        assert len(episode_list) == 3
        assert episode_list[0] == 1

    def test_load_from_cache_pydantic_model(self, episode_repo):
        """Should handle Pydantic model cache data."""
        from collections import namedtuple

        CacheData = namedtuple("CacheData", ["episode_urls"])
        cache_data = CacheData(episode_urls=["http://ep1.com", "http://ep2.com"])

        episode_repo.load_from_cache("Naruto", cache_data)

        episode_list = episode_repo.get_episode_list("Naruto")
        assert len(episode_list) == 2

    def test_load_from_cache_empty(self, episode_repo):
        """Should handle empty cache data gracefully."""
        cache_data = {"episode_urls": []}

        episode_repo.load_from_cache("Naruto", cache_data)

        # Should not crash, return empty
        assert episode_repo.get_episode_list("Naruto") == []

    def test_get_next_available_episode(self, episode_repo):
        """Should find next available episode from given number."""
        titles = [f"Episode {i + 1}" for i in range(10)]
        urls = [f"http://ep{i + 1}.com" for i in range(10)]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        result = episode_repo.get_next_available_episode("Naruto", 5)
        assert result == (6, "http://ep6.com")

    def test_get_next_available_episode_at_end(self, episode_repo):
        """Should return None when at end of episodes."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")

        result = episode_repo.get_next_available_episode("Naruto", 2)
        assert result is None

    def test_get_next_available_episode_multiple_sources(self, episode_repo):
        """Should find best next episode across multiple sources."""
        # Source 1: 5 episodes
        titles1 = [f"Episode {i + 1}" for i in range(5)]
        urls1 = [f"http://s1-ep{i + 1}.com" for i in range(5)]

        # Source 2: 10 episodes
        titles2 = [f"Episode {i + 1}" for i in range(10)]
        urls2 = [f"http://s2-ep{i + 1}.com" for i in range(10)]

        episode_repo.add_episode_list("Naruto", titles1, urls1, "source1")
        episode_repo.add_episode_list("Naruto", titles2, urls2, "source2")

        # Looking for next after 5 should find it in source2
        result = episode_repo.get_next_available_episode("Naruto", 5)
        assert result == (6, "http://s2-ep6.com")

    def test_clear_episode_state(self, episode_repo):
        """Should clear episode state for an anime."""
        titles = ["Episode 1", "Episode 2"]
        urls = ["http://ep1.com", "http://ep2.com"]

        episode_repo.add_episode_list("Naruto", titles, urls, "animefire")
        assert len(episode_repo.get_episode_list("Naruto")) > 0

        episode_repo.clear_episode_state("Naruto")
        assert episode_repo.get_episode_list("Naruto") == []

    def test_reset_singleton(self):
        """Should clear singleton instance on reset."""
        repo1 = EpisodeRepository()
        titles = ["Episode 1"]
        urls = ["http://ep1.com"]
        repo1.add_episode_list("Naruto", titles, urls, "animefire")

        EpisodeRepository.reset_singleton()

        repo2 = EpisodeRepository()
        assert repo2.get_episode_list("Naruto") == []

    def test_search_episodes_continues_when_one_source_fails(self, episode_repo):
        """Should swallow scraper exceptions and keep successful results."""

        class WorkingScraper:
            def search_episodes(self, anime: str, url: str, params):
                return [
                    ScrapedEpisodes(titles=["Episode 1"], urls=["http://ep1.com"], source="working")
                ]

        class FailingScraper:
            def search_episodes(self, anime: str, url: str, params):
                raise RuntimeError("renderer timeout")

        episode_repo.set_sources({"working": WorkingScraper(), "failing": FailingScraper()})

        episode_repo.search_episodes(
            "Naruto",
            {
                "Naruto": [
                    ("http://working.example", "working", None),
                    ("http://failing.example", "failing", None),
                ]
            },
        )

        assert episode_repo.get_episode_list("Naruto") == [1]
        assert episode_repo.get_last_search_failures("Naruto") == [("failing", "renderer timeout")]

    def test_search_episodes_records_all_failures_without_raising(self, episode_repo):
        """Should record failures when every scraper errors."""

        class FailingScraper:
            def __init__(self, message: str):
                self.message = message

            def search_episodes(self, anime: str, url: str, params):
                raise RuntimeError(self.message)

        episode_repo.set_sources(
            {
                "source1": FailingScraper("timeout"),
                "source2": FailingScraper("network error"),
            }
        )

        episode_repo.search_episodes(
            "Bleach",
            {
                "Bleach": [
                    ("http://source1.example", "source1", None),
                    ("http://source2.example", "source2", None),
                ]
            },
        )

        assert episode_repo.get_episode_list("Bleach") == []
        assert sorted(episode_repo.get_last_search_failures("Bleach")) == [
            ("source1", "timeout"),
            ("source2", "network error"),
        ]

    def test_search_episodes_waits_for_all_sources_before_returning(self, episode_repo):
        """Should block until all sources complete so caller sees complete state."""

        slow_ran = []

        class FastScraper:
            def search_episodes(self, anime: str, url: str, params):
                episode_repo.add_episode_list(
                    anime, ["Ep1", "Ep2"], ["http://u1.com", "http://u2.com"], "fast"
                )

        class SlowScraper:
            def search_episodes(self, anime: str, url: str, params):
                time.sleep(0.1)
                slow_ran.append(True)
                episode_repo.add_episode_list(anime, ["Ep1"], ["http://slow-ep1.com"], "slow")

        episode_repo.set_sources({"fast": FastScraper(), "slow": SlowScraper()})

        episode_repo.search_episodes(
            "One Piece",
            {
                "One Piece": [
                    ("http://fast.example", "fast", None),
                    ("http://slow.example", "slow", None),
                ]
            },
        )

        assert slow_ran, "slow source must complete before search_episodes returns"
        assert episode_repo.get_episode_list("One Piece") == [1, 2]

    def test_search_episodes_deadline_returns_fast_partial_and_retires_pool(
        self, episode_repo, monkeypatch
    ):
        """A stuck source must not block fast results or the next search."""
        monkeypatch.setattr(settings.performance, "search_timeout_seconds", 0.1)
        monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
        started = Event()
        release = Event()
        finished = Event()

        class FastScraper:
            name = "fast"

            def search_episodes(self, anime: str, url: str, params):
                return [
                    ScrapedEpisodes(
                        titles=["Ep1", "Ep2"],
                        urls=["http://u1.com", "http://u2.com"],
                        source="fast",
                    )
                ]

        class SlowScraper:
            name = "slow"

            def search_episodes(self, anime: str, url: str, params):
                started.set()
                try:
                    release.wait(timeout=2)
                    return [
                        ScrapedEpisodes(titles=["Ep1"], urls=["http://slow.com"], source="slow")
                    ]
                finally:
                    finished.set()

        class FreshScraper:
            name = "fresh"

            def search_episodes(self, anime: str, url: str, params):
                return [ScrapedEpisodes(titles=["Ep1"], urls=["http://fresh.com"], source="fresh")]

        episode_repo.set_sources(
            {"fast": FastScraper(), "slow": SlowScraper(), "fresh": FreshScraper()}
        )
        began = time.monotonic()
        try:
            episode_repo.search_episodes(
                "Blocked",
                {
                    "Blocked": [
                        ("http://fast.example", "fast", None),
                        ("http://slow.example", "slow", None),
                    ]
                },
            )
            elapsed = time.monotonic() - began
            assert elapsed < 1
            assert started.wait(timeout=1)
            assert episode_repo.get_episode_list("Blocked") == [1, 2]
            failures = episode_repo.get_last_search_failures("Blocked")
            assert failures == [("slow", "Anime source search deadline exceeded")]

            fresh_began = time.monotonic()
            episode_repo.search_episodes(
                "Fresh",
                {"Fresh": [("http://fresh.example", "fresh", None)]},
            )
            assert time.monotonic() - fresh_began < 0.5
            assert episode_repo.get_episode_list("Fresh") == [1]
        finally:
            release.set()
            assert finished.wait(timeout=1)

        # Late work from the timed-out source must not mutate repository state.
        time.sleep(0.05)
        assert episode_repo.get_all_episode_sources("Blocked", 1) == [("http://u1.com", "fast")]

    def test_search_episodes_cancellation_returns_promptly(self, episode_repo, monkeypatch):
        """A cancellation event stops waiting and keeps the shared pool usable."""
        monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
        started = Event()
        release = Event()
        finished = Event()
        cancel_event = Event()

        class SlowScraper:
            name = "slow"

            def search_episodes(self, anime: str, url: str, params):
                started.set()
                cancel_event.set()
                try:
                    release.wait(timeout=2)
                    return [
                        ScrapedEpisodes(titles=["Ep1"], urls=["http://slow.com"], source="slow")
                    ]
                finally:
                    finished.set()

        class FreshScraper:
            name = "fresh"

            def search_episodes(self, anime: str, url: str, params):
                return [ScrapedEpisodes(titles=["Ep1"], urls=["http://fresh.com"], source="fresh")]

        episode_repo.set_sources({"slow": SlowScraper(), "fresh": FreshScraper()})
        try:
            began = time.monotonic()
            episode_repo.search_episodes(
                "Cancelled",
                {"Cancelled": [("http://slow.example", "slow", None)]},
                cancel_event=cancel_event,
            )
            assert time.monotonic() - began < 1
            assert started.wait(timeout=1)
            assert episode_repo.get_episode_list("Cancelled") == []
            assert episode_repo.get_last_search_failures("Cancelled") == []

            fresh_began = time.monotonic()
            episode_repo.search_episodes(
                "Fresh",
                {"Fresh": [("http://fresh.example", "fresh", None)]},
            )
            assert time.monotonic() - fresh_began < 0.5
            assert episode_repo.get_episode_list("Fresh") == [1]
        finally:
            release.set()
            assert finished.wait(timeout=1)

        time.sleep(0.05)
        assert episode_repo.get_episode_list("Cancelled") == []

    def test_search_episodes_propagates_cooperative_deadline(self, episode_repo, monkeypatch):
        """Workers see the active search deadline and stop cooperative waits."""
        monkeypatch.setattr(settings.performance, "search_timeout_seconds", 0.05)
        seen_deadlines = []

        class DeadlineScraper:
            name = "slow"

            def search_episodes(self, anime: str, url: str, params):
                seen_deadlines.append(current_search_deadline())
                sleep_with_search_deadline(5)

        episode_repo.set_sources({"slow": DeadlineScraper()})
        began = time.monotonic()
        episode_repo.search_episodes(
            "Deadline",
            {"Deadline": [("http://slow.example", "slow", None)]},
        )
        assert time.monotonic() - began < 1
        assert seen_deadlines and seen_deadlines[0] is not None
        assert episode_repo.get_episode_list("Deadline") == []
        assert episode_repo.get_last_search_failures("Deadline")[0][0] == "slow"

    def test_search_episodes_emits_partial_results_as_sources_finish(self, episode_repo):
        """Partial callback receives progress snapshots while slower work runs."""
        allow_slow = Event()
        snapshots = []

        class FastScraper:
            name = "fast"

            def search_episodes(self, anime: str, url: str, params):
                return [
                    ScrapedEpisodes(
                        titles=["Ep1", "Ep2"],
                        urls=["http://fast1.com", "http://fast2.com"],
                        source="fast",
                    )
                ]

        class SlowScraper:
            name = "slow"

            def search_episodes(self, anime: str, url: str, params):
                assert allow_slow.wait(timeout=2)
                return [ScrapedEpisodes(titles=["Ep1"], urls=["http://slow.com"], source="slow")]

        def on_partial(metadata):
            snapshots.append(metadata)
            if metadata["completed_sources"] == ["fast"]:
                allow_slow.set()

        episode_repo.set_sources({"fast": FastScraper(), "slow": SlowScraper()})
        episode_repo.search_episodes(
            "Partial",
            {
                "Partial": [
                    ("http://fast.example", "fast", None),
                    ("http://slow.example", "slow", None),
                ]
            },
            on_partial_results=on_partial,
        )

        assert len(snapshots) == 2
        first = snapshots[0]
        assert first["total_sources"] == 2
        assert first["completed_sources"] == ["fast"]
        assert first["pending_sources"] == ["slow"]
        assert first["episode_count"] == 2
        assert snapshots[-1]["completed_sources"] == ["fast", "slow"]
        assert snapshots[-1]["pending_sources"] == []
        assert episode_repo.get_all_episode_sources("Partial", 1) == [
            ("http://fast1.com", "fast"),
            ("http://slow.com", "slow"),
        ]

    def test_search_episodes_isolates_malformed_batch_merge_failure(self, episode_repo):
        """A malformed batch from one source must not abort other sources."""
        snapshots = []

        class BadScraper:
            name = "bad"

            def search_episodes(self, anime: str, url: str, params):
                return [
                    ScrapedEpisodes(
                        titles=["Ep1", "Ep2"],
                        urls=["http://only-one.com"],
                        source="bad",
                    )
                ]

        class GoodScraper:
            name = "good"

            def search_episodes(self, anime: str, url: str, params):
                return [ScrapedEpisodes(titles=["Ep1"], urls=["http://good.com"], source="good")]

        episode_repo.set_sources({"bad": BadScraper(), "good": GoodScraper()})
        episode_repo.search_episodes(
            "Malformed",
            {
                "Malformed": [
                    ("http://bad.example", "bad", None),
                    ("http://good.example", "good", None),
                ]
            },
            on_partial_results=snapshots.append,
        )

        assert episode_repo.get_episode_list("Malformed") == [1]
        assert episode_repo.get_all_episode_sources("Malformed", 1) == [("http://good.com", "good")]
        assert episode_repo.get_last_search_failures("Malformed") == [
            ("bad", "Mismatched episodes: 2 titles vs 1 URLs")
        ]
        assert snapshots
        assert snapshots[-1]["completed_sources"] == ["good"]
        assert snapshots[-1]["failed_sources"] == ["bad"]

    def test_search_episodes_late_completion_records_deadline_message(
        self, episode_repo, monkeypatch
    ):
        """A source finishing after the deadline without error records a timeout."""
        monkeypatch.setattr(settings.performance, "search_timeout_seconds", 0.05)
        finished = Event()

        class LateScraper:
            name = "late"

            def search_episodes(self, anime: str, url: str, params):
                try:
                    time.sleep(0.1)
                    return [
                        ScrapedEpisodes(titles=["Ep1"], urls=["http://late.com"], source="late")
                    ]
                finally:
                    finished.set()

        episode_repo.set_sources({"late": LateScraper()})
        episode_repo.search_episodes(
            "Late",
            {"Late": [("http://late.example", "late", None)]},
        )

        assert finished.wait(timeout=1)
        assert episode_repo.get_episode_list("Late") == []
        assert episode_repo.get_last_search_failures("Late") == [
            ("late", "Anime source search deadline exceeded")
        ]

    def test_search_episodes_falls_back_to_comma_source_and_skips_invalid(self, episode_repo):
        """Comma-separated sources use the first valid entry; unknown sources are pruned."""

        class WorkingScraper:
            name = "working"

            def search_episodes(self, anime: str, url: str, params):
                return [ScrapedEpisodes(titles=["Ep1"], urls=["http://ep1.com"], source="working")]

        episode_repo.set_sources({"working": WorkingScraper()})
        episode_repo.search_episodes(
            "Fallback",
            {
                "Fallback": [
                    ("http://missing.example", "missing, working", None),
                    ("http://invalid.example", "unknown", None),
                ]
            },
        )
        assert episode_repo.get_all_episode_sources("Fallback", 1) == [
            ("http://ep1.com", "working")
        ]

    def test_get_episode_list_ignores_outlier_source(self, episode_repo):
        """Should drop absurdly long lists caused by scraper bugs."""
        normal_titles = [f"Ep {i}" for i in range(1, 13)]
        normal_urls = [f"http://example.com/{i}" for i in range(1, 13)]
        outlier_titles = [f"Ep {i}" for i in range(1, 6811)]
        outlier_urls = [f"http://bad.com/{i}" for i in range(1, 6811)]

        episode_repo.add_episode_list("Anime", normal_titles, normal_urls, "animefire")
        episode_repo.add_episode_list("Anime", outlier_titles, outlier_urls, "anroll")

        assert episode_repo.get_episode_list("Anime") == list(range(1, 13))
