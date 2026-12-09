"""Tests for the Otakulogia GraphQL scraper.

Only the external boundary (the GraphQL POST) is mocked; the plugin's request
building, season expansion, deadline propagation and quality ordering all run
for real.
"""

import pytest
import httpx
from unittest.mock import MagicMock, patch

from models.models import AnimeMetadata
from scrapers.plugins.otakulogia import Otakulogia
from scrapers.core.search_deadline import current_search_deadline, use_search_deadline


def _wrapped(records: list[dict]) -> dict:
    """Mimic the API's random-keyed wrapper around a JSON-scalar array."""
    return {"RANDOM_key_9f": records}


def _response(data: dict) -> MagicMock:
    response = MagicMock()
    response.json.return_value = {"data": data}
    return response


SEARCH_ITEMS = [
    {"upstreamCid": 8160, "name": "Naruto SD", "slug": "naruto-sd"},
    {"upstreamCid": 1216, "name": "Naruto: Blood Prison", "slug": "naruto-blood-prison"},
]

SEASONS = [
    {"upstreamTid": 4710, "name": "Temporada 01 | Legendado"},
    {"upstreamTid": 7035, "name": "Temporada 03 | Legendado"},
]

FLAT_EPISODES = [
    {"upstreamId": 3, "title": "EP 2 | LEG"},
    {"upstreamId": 1, "title": "EP 1 | LEG"},
]


def _event() -> MagicMock:
    event = MagicMock()
    event.is_set.return_value = False
    return event


def _router(items, seasons_by_cid, episodes_by_cid=None, anime_by_slug=None):
    """Build an ``http_request_with_retry`` side effect keyed by operation."""

    def side_effect(method, url, **kwargs):
        query = kwargs["json"]["query"]
        variables = kwargs["json"]["variables"]
        if "SearchAnimes" in query:
            return _response({"searchAnimes": {"total": len(items), "items": items}})
        if "AnimeBySlug" in query:
            return _response({"animeBySlug": anime_by_slug})
        if "AnimeCatalogDetail" in query:
            cid = variables["upstreamCid"]
            if "episodes" in query:
                return _response(
                    {"animeCatalogDetail": {"episodes": (episodes_by_cid or {}).get(cid, [])}}
                )
            return _response(
                {"animeCatalogDetail": {"seasons": (seasons_by_cid or {}).get(cid, [])}}
            )
        raise AssertionError(f"unexpected query: {query}")

    return side_effect


class TestOtakulogiaScraper:
    def setup_method(self):
        self.scraper = Otakulogia()

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_returns_one_entry_per_season(self, mock_req):
        mock_req.side_effect = _router(SEARCH_ITEMS, {8160: SEASONS, 1216: SEASONS})

        results = self.scraper.search_anime("naruto")

        assert len(results) == 4
        sd = next(r for r in results if r.title == "Naruto SD Temporada 3 Legendado")
        assert sd.url == "https://otakulogia.com/anime/naruto-sd"
        assert sd.source == "otakulogia"
        assert sd.params == {
            "cid": "8160",
            "slug": "naruto-sd",
            "tid": 7035,
            "season": 3,
        }

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_flat_catalog_yields_single_entry(self, mock_req):
        mock_req.side_effect = _router(SEARCH_ITEMS, {})

        results = self.scraper.search_anime("naruto")

        titles = {r.title for r in results}
        assert titles == {"Naruto SD", "Naruto: Blood Prison"}
        sd = next(r for r in results if r.title == "Naruto SD")
        assert sd.url == "https://otakulogia.com/anime/naruto-sd"
        assert sd.params == {"cid": "8160", "slug": "naruto-sd"}

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_falls_back_to_slug_catalog(self, mock_req):
        mock_req.side_effect = _router(
            [],
            {35679: [{"upstreamTid": 7317, "name": "Temporada 01 | Legendado"}]},
            anime_by_slug={
                "upstreamCid": 35679,
                "name": "Tenkousaki no Seiso Karen na Bishoujo",
                "slug": "tenkousaki-no-seiso-karen-na-bishoujo",
            },
        )

        results = self.scraper.search_anime("Tenkousaki no Seiso Karen na Bishoujo")

        assert len(results) == 1
        result = results[0]
        assert result.title == "Tenkousaki no Seiso Karen na Bishoujo"
        assert result.url == "https://otakulogia.com/anime/tenkousaki-no-seiso-karen-na-bishoujo"
        assert result.params == {
            "cid": "35679",
            "slug": "tenkousaki-no-seiso-karen-na-bishoujo",
            "tid": 7317,
            "season": 1,
        }

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_prefers_catalog_search_over_slug_lookup(self, mock_req):
        operations = []

        def side_effect(method, url, **kwargs):
            operations.append(kwargs["json"]["query"])
            return _router(SEARCH_ITEMS, {})(method, url, **kwargs)

        mock_req.side_effect = side_effect

        self.scraper.search_anime("naruto")

        assert "SearchAnimes" in operations[0]
        assert all("AnimeBySlug" not in operation for operation in operations)

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_empty_returns_empty_list(self, mock_req):
        mock_req.side_effect = _router([], {}, anime_by_slug=None)

        assert self.scraper.search_anime("nothing") == []

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_deadline_propagates_to_parallel_season_requests(self, mock_req):
        mock_req.side_effect = _router(SEARCH_ITEMS, {})
        observed_deadlines = []

        def fetch_catalog(cid, slug, title):
            observed_deadlines.append(current_search_deadline())
            return [AnimeMetadata(title=title, url=f"https://x/{cid}", source="otakulogia")]

        with patch(
            "scrapers.plugins.otakulogia._metadata_from_catalog",
            side_effect=fetch_catalog,
        ):
            with use_search_deadline(123.0):
                results = self.scraper.search_anime("naruto")

        assert len(results) == 2
        assert observed_deadlines == [123.0, 123.0]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_isolates_failing_catalog(self, mock_req):
        def side_effect(method, url, **kwargs):
            query = kwargs["json"]["query"]
            variables = kwargs["json"]["variables"]
            if "SearchAnimes" in query:
                return _response({"searchAnimes": {"total": 2, "items": SEARCH_ITEMS}})
            if "AnimeCatalogDetail" in query:
                if variables["upstreamCid"] == 1216:
                    raise RuntimeError("unexpected API shape for cid 1216")
                return _response({"animeCatalogDetail": {"seasons": SEASONS}})
            raise AssertionError(query)

        mock_req.side_effect = side_effect

        results = self.scraper.search_anime("naruto")

        by_title = {r.title: r for r in results}
        assert "Naruto SD Temporada 3 Legendado" in by_title
        # The failing catalog degrades to a flat entry instead of aborting.
        assert by_title["Naruto: Blood Prison"].params == {
            "cid": "1216",
            "slug": "naruto-blood-prison",
        }

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_uses_catalog_title_for_first_subbed_season(self, mock_req):
        mock_req.side_effect = _router(
            [{"upstreamCid": 555, "name": "Otome Kaijuu Caramelise", "slug": "otome"}],
            {555: [{"upstreamTid": 900, "name": "Temporada 01 | Legendado"}]},
        )

        results = self.scraper.search_anime("otome")

        assert len(results) == 1
        assert results[0].title == "Otome Kaijuu Caramelise"
        assert results[0].params == {
            "cid": "555",
            "slug": "otome",
            "tid": 900,
            "season": 1,
        }

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_movie_entry(self, mock_req):
        mock_req.side_effect = _router(
            [{"upstreamCid": 33205, "name": "Jujutsu Kaisen", "slug": "jujutsu"}],
            {33205: [{"upstreamTid": 300, "name": "Jujutsu Kaisen 0 Movie"}]},
        )

        results = self.scraper.search_anime("jujutsu")

        assert len(results) == 1
        assert results[0].title == "Jujutsu Kaisen 0 Movie"
        assert results[0].params == {"cid": "33205", "slug": "jujutsu", "tid": 300}

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_part_seasons_anchor_on_catalog_title(self, mock_req):
        # Part-based catalogs name their seasons "T01: Parte III" with no anime
        # name of their own. The entry must anchor on the catalog and map the part
        # number (roman or arabic) to a season so it merges with other sources.
        seasons = [
            {"upstreamTid": 201, "name": "T01: Parte I | Legendado"},
            {"upstreamTid": 202, "name": "T01: Parte II | Dublado"},
            {"upstreamTid": 7312, "name": "T01: Parte III | Legendado"},
        ]
        mock_req.side_effect = _router(
            [{"upstreamCid": 34091, "name": "Kimi no Koto", "slug": "kimi"}],
            {34091: seasons},
        )

        results = self.scraper.search_anime("kimi")

        by_title = {r.title: r for r in results}
        assert set(by_title) == {
            "Kimi no Koto",
            "Kimi no Koto Temporada 2 Dublado",
            "Kimi no Koto Temporada 3 Legendado",
        }
        assert by_title["Kimi no Koto Temporada 3 Legendado"].params == {
            "cid": "34091",
            "slug": "kimi",
            "tid": 7312,
            "season": 3,
        }

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_anime_ignores_catalogs_without_cid(self, mock_req):
        mock_req.side_effect = _router(
            [
                {"upstreamCid": 0, "name": "Invalid", "slug": "invalid"},
                {"upstreamCid": 42, "name": "Valid", "slug": "valid"},
            ],
            {},
        )

        results = self.scraper.search_anime("x")

        assert [r.title for r in results] == ["Valid"]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_uses_tid_param(self, mock_req):
        captured_tids = []

        def side_effect(method, url, **kwargs):
            query = kwargs["json"]["query"]
            variables = kwargs["json"]["variables"]
            if "AnimeCatalogDetail" in query:
                captured_tids.append(variables.get("upstreamTid"))
                return _response({"animeCatalogDetail": {"episodes": FLAT_EPISODES}})
            raise AssertionError(query)

        mock_req.side_effect = side_effect

        result = self.scraper.search_episodes(
            "Jujutsu",
            "https://otakulogia.com/anime/jujutsu",
            {"cid": "33205", "slug": "jujutsu", "tid": 200, "season": 3},
        )

        assert result[0].season == 3
        assert captured_tids == [200]
        # The API rejects a string-typed season id.
        assert isinstance(captured_tids[0], int)

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_selects_requested_season(self, mock_req):
        captured_tids = []

        def side_effect(method, url, **kwargs):
            query = kwargs["json"]["query"]
            variables = kwargs["json"]["variables"]
            if "AnimeCatalogDetail" in query and "episodes" not in query:
                return _response({"animeCatalogDetail": {"seasons": SEASONS}})
            if "AnimeCatalogDetail" in query:
                captured_tids.append(variables.get("upstreamTid"))
                return _response({"animeCatalogDetail": {"episodes": FLAT_EPISODES}})
            raise AssertionError(query)

        mock_req.side_effect = side_effect

        result = self.scraper.search_episodes(
            "Jujutsu", "https://otakulogia.com/anime/jujutsu", {"cid": "33205", "season": 3}
        )

        assert result[0].season == 3
        assert captured_tids == [7035]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_flat_catalog(self, mock_req):
        captured_variables = []

        def side_effect(method, url, **kwargs):
            query = kwargs["json"]["query"]
            variables = kwargs["json"]["variables"]
            if "AnimeCatalogDetail" in query and "episodes" not in query:
                return _response({"animeCatalogDetail": {"seasons": []}})
            if "AnimeCatalogDetail" in query:
                captured_variables.append(variables)
                return _response({"animeCatalogDetail": {"episodes": FLAT_EPISODES}})
            raise AssertionError(query)

        mock_req.side_effect = side_effect

        result = self.scraper.search_episodes(
            "Naruto SD", "https://otakulogia.com/anime/naruto-sd", {"cid": "8160"}
        )

        assert len(result) == 1
        batch = result[0]
        assert batch.season == 1
        assert batch.source == "otakulogia"
        # Sorted ascending by episode number parsed from ``title``.
        assert batch.titles == ["Episódio 1", "Episódio 2"]
        assert batch.urls == [
            "https://otakulogia.com/watch/1",
            "https://otakulogia.com/watch/3",
        ]
        assert captured_variables == [{"upstreamCid": 8160}]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_rebases_continuous_numbering(self, mock_req):
        # Otakulogia keeps a running count across parts: season 3 starts at EP 25.
        # The scraper should rebase it so the batch begins at episode 1.
        part_three = [
            {"upstreamId": 25, "title": "EP 25 | LEG"},
            {"upstreamId": 26, "title": "EP 26 | LEG"},
            {"upstreamId": 27, "title": "EP 27 | LEG"},
        ]

        def side_effect(method, url, **kwargs):
            query = kwargs["json"]["query"]
            if "AnimeCatalogDetail" in query and "episodes" in query:
                return _response({"animeCatalogDetail": {"episodes": part_three}})
            raise AssertionError(query)

        mock_req.side_effect = side_effect

        result = self.scraper.search_episodes(
            "Kimi no Koto",
            "https://otakulogia.com/anime/kimi",
            {"cid": "33205", "slug": "kimi", "tid": 7035, "season": 3},
        )

        batch = result[0]
        assert batch.titles == ["Episódio 1", "Episódio 2", "Episódio 3"]
        # URLs stay pinned to the original video ids.
        assert batch.urls == [
            "https://otakulogia.com/watch/25",
            "https://otakulogia.com/watch/26",
            "https://otakulogia.com/watch/27",
        ]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_missing_cid_returns_empty(self, mock_req):
        result = self.scraper.search_episodes("x", "https://otakulogia.com/", None)
        assert result == []
        mock_req.assert_not_called()

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_episodes_detail_failure_returns_empty(self, mock_req):
        mock_req.side_effect = httpx.ConnectError("boom")

        result = self.scraper.search_episodes(
            "x", "https://otakulogia.com/anime/x", {"cid": "1", "tid": 2, "season": 1}
        )

        assert result == []

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_player_src_prefers_fhd(self, mock_req):
        record = {
            "id": "1",
            "video_url_fhd": "https://cdn.example/fhd.mp4",
            "video_url": "https://cdn.example/hd.mp4",
            "video_url_sd": "",
        }
        mock_req.return_value = _response({"SingleVideo": _wrapped([record])})
        container: list = []

        self.scraper.search_player_src("https://otakulogia.com/watch/1", container, _event())

        # FHD first, then the standard URL; empty SD skipped.
        assert container == ["https://cdn.example/fhd.mp4", "https://cdn.example/hd.mp4"]

    @patch("scrapers.plugins.otakulogia.http_request_with_retry")
    def test_search_player_src_no_source_raises(self, mock_req):
        mock_req.return_value = _response({"SingleVideo": _wrapped([])})

        with pytest.raises(Exception):
            self.scraper.search_player_src("https://otakulogia.com/watch/1", [], _event())

    def test_search_player_src_invalid_url_raises(self):
        with pytest.raises(Exception):
            self.scraper.search_player_src("https://otakulogia.com/bad", [], _event())
