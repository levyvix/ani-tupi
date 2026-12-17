"""Tests for the current and legacy AnRoll scraper flows."""

import base64

from unittest.mock import MagicMock, patch

import pytest

from scrapers.plugins.anroll import HEADERS, AnRoll

ANIME_PAGE_HTML = """
<html><body>
  <a href="https://anroll.io/53289/">Primeiro Episódio</a>
  <a href="https://anroll.io/60098/">Último Episódio</a>
</body></html>
"""

SIDEBAR_HTML = """
<html><body>
  <div class="ep-list-box">
    <a href="https://anroll.io/53289/">01 Ep</a>
    <a href="https://anroll.io/53633/">02 Ep</a>
    <a href="https://anroll.io/60098/">12 Ep</a>
  </div>
</body></html>
"""


def _html_response(html: str) -> MagicMock:
    response = MagicMock()
    response.text = html
    response.raise_for_status = MagicMock()
    return response


class TestAnRollEpisodes:
    def setup_method(self):
        self.scraper = AnRoll()

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_search_episodes_uses_sidebar_not_id_range(self, mock_get):
        mock_get.side_effect = [
            _html_response(ANIME_PAGE_HTML),
            _html_response(SIDEBAR_HTML),
        ]

        result = self.scraper.search_episodes(
            "Aishiteru Game wo Owarasetai",
            "https://anroll.io/anime/aishiteru-game-wo-owarasetai/",
            None,
        )

        assert mock_get.call_count == 2
        assert len(result) == 1
        assert result[0].source == "anroll"
        assert len(result[0].urls) == 3
        assert result[0].urls[0] == "https://anroll.io/53289/"
        assert result[0].urls[-1] == "https://anroll.io/60098/"

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_episodes_from_sidebar_parses_ep_list_box(self, mock_get):
        mock_get.return_value = _html_response(SIDEBAR_HTML)

        titles, urls = self.scraper._episodes_from_sidebar("https://anroll.io/53289/")

        assert len(titles) == 3
        assert titles[0] == "Ep.001"
        assert urls[1] == "https://anroll.io/53633/"

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_episodes_from_sidebar_returns_empty_without_box(self, mock_get):
        mock_get.return_value = _html_response("<html></html>")

        titles, urls = self.scraper._episodes_from_sidebar("https://anroll.io/53289/")

        assert titles == []
        assert urls == []


SEARCH_ANIME_HTML = """
<html><body>
  <article class="anime-card">
    <a href="https://anroll.io/anime/mao/">
      <img alt="Mao" />
    </a>
  </article>
</body></html>
"""


class TestAnRollSearchAnimeAndPlayer:
    def setup_method(self):
        self.scraper = AnRoll()

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_search_anime_returns_results(self, mock_get):
        mock_get.return_value = _html_response(SEARCH_ANIME_HTML)

        results = self.scraper.search_anime("mao")

        assert len(results) == 1
        assert results[0].title == "Mao"
        assert results[0].url == "https://anroll.io/anime/mao/"
        assert results[0].source == "anroll"

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_search_anime_parses_current_anroll_domain(self, mock_get):
        mock_get.return_value = _html_response(
            """
            <div class="title"><a href="https://anroll.cc/animes/one-piece/">One Piece</a></div>
            <div class="title"><a href="https://anroll.cc/animes/one-piece-dublado/">One Piece Dublado</a></div>
            <div class="title"><a href="https://anroll.cc/animes/one-piece/">One Piece</a></div>
            """
        )

        results = self.scraper.search_anime("One Piece")

        assert [(result.title, result.url) for result in results] == [
            ("One Piece", "https://anroll.cc/animes/one-piece/"),
            ("One Piece Dublado", "https://anroll.cc/animes/one-piece-dublado/"),
        ]

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_search_episodes_parses_current_episode_routes(self, mock_get):
        mock_get.return_value = _html_response(
            """
            <div class="episodes">
              <div class="item"><a href="/episodios/one-piece-episodio-1/">Episódio 1</a></div>
              <div class="item"><a href="/episodios/one-piece-episodio-2/">Episódio 2</a></div>
              <div class="item"><a href="/episodios/one-piece-episodio-2/">Episódio 2</a></div>
            </div>
            """
        )

        batches = self.scraper.search_episodes(
            "One Piece", "https://anroll.cc/animes/one-piece/", None
        )

        assert len(batches) == 1
        assert batches[0].titles == ["Episódio 1", "Episódio 2"]
        assert batches[0].urls == [
            "https://anroll.cc/episodios/one-piece-episodio-1/",
            "https://anroll.cc/episodios/one-piece-episodio-2/",
        ]

    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_search_episodes_keeps_only_requested_season_links(self, mock_get):
        mock_get.return_value = _html_response(
            """
            <div class="episodios grid">
              <article class="item se episodes">
                <a href="/episodios/jujutsu-kaisen-dublado-episodio-1/">Episódio 1</a>
              </article>
              <article class="item se episodes">
                <a href="/episodios/jujutsu-kaisen-dublado-episodio-24/">Episódio 24</a>
              </article>
              <article class="item se episodes">
                <a href="/episodios/jujutsu-kaisen-2-dublado-episodio-1/">Episódio 1</a>
              </article>
              <article class="item se episodes">
                <a href="/episodios/jujutsu-kaisen-3-dublado-episodio-1/">Episódio 1</a>
              </article>
              <article class="item se episodes">
                <a href="/episodios/jujutsu-kaisen-3-dublado-episodio-2/">Episódio 2</a>
              </article>
            </div>
            """
        )
        batches = self.scraper.search_episodes(
            "Jujutsu Kaisen 3 Dublado",
            "https://anroll.cc/animes/jujutsu-kaisen-3-dublado/",
            None,
        )
        assert len(batches) == 1
        assert batches[0].titles == ["Episódio 1", "Episódio 2"]
        assert batches[0].urls == [
            "https://anroll.cc/episodios/jujutsu-kaisen-3-dublado-episodio-1/",
            "https://anroll.cc/episodios/jujutsu-kaisen-3-dublado-episodio-2/",
        ]

    @patch("scrapers.plugins.anroll.resolve_blogger_token")
    @patch("scrapers.plugins.anroll.store_player_source")
    @patch("scrapers.plugins.anroll.http_get_with_retry")
    def test_current_player_api_resolves_real_video_url(self, mock_get, mock_store, mock_resolve):
        encoded = base64.b64encode(b"blogger-token"[::-1]).decode("ascii")
        episode_response = _html_response(
            '<ul id="playeroptionsul"><li class="dooplay_player_option" '
            'data-post="123" data-type="tv" data-nume="1"></li></ul>'
        )
        api_response = _html_response("")
        api_response.json.return_value = {"embed_url": "https://anroll.cc/player/?id=123"}
        player_response = _html_response(f'<script>var jw = {{"file":"{encoded}"}};</script>')
        mock_get.side_effect = [episode_response, api_response, player_response]
        mock_resolve.return_value = "https://video.example/episode.mp4"
        mock_store.side_effect = lambda sources, _event, source: sources.append(source)
        event = MagicMock()
        event.is_set.return_value = False
        container = []

        self.scraper.search_player_src(
            "https://anroll.cc/episodios/one-piece-episodio-1/", container, event
        )

        assert mock_get.call_count == 3
        mock_resolve.assert_called_once_with("blogger-token")
        assert container == ["https://video.example/episode.mp4"]

    @patch("scrapers.plugins.anroll.store_player_source")
    @patch("scrapers.plugins.anroll.SeleniumWebDriver")
    def test_search_player_src_extracts_video_url(self, mock_selenium_cls, mock_store):
        mock_store.return_value = True
        event = MagicMock()
        event.is_set.return_value = False

        mock_driver_instance = MagicMock()
        mock_driver_instance.__enter__ = MagicMock(return_value=mock_driver_instance)
        mock_driver_instance.__exit__ = MagicMock(return_value=False)
        mock_selenium_cls.return_value = mock_driver_instance

        iframe_el = MagicMock()
        iframe_el.get_attribute.return_value = "https://anidrive.example.com/embed/abc"
        mock_driver_instance.driver.find_elements.return_value = [iframe_el]
        mock_driver_instance.driver.execute_script.return_value = [
            "https://googlevideo.com/videoplayback?id=abc"
        ]

        container = []
        self.scraper.search_player_src("https://anroll.io/53289/", container, event)

        mock_store.assert_called_once_with(
            container, event, "https://googlevideo.com/videoplayback?id=abc"
        )

    @patch("scrapers.plugins.anroll.wait_for_media_url")
    @patch("scrapers.plugins.anroll.store_player_source")
    @patch("scrapers.plugins.anroll.SeleniumWebDriver")
    def test_player_extraction_reuses_browser_between_calls(
        self, mock_selenium_cls, mock_store, mock_wait
    ):
        mock_store.return_value = True
        mock_wait.return_value = ("https://googlevideo.com/videoplayback?id=abc", 0.1)
        driver = MagicMock()
        mock_selenium_cls.return_value = driver
        event = MagicMock()
        event.is_set.return_value = False

        self.scraper.search_player_src("https://anidrive.click/embed/abc", [], event)
        self.scraper.search_player_src("https://anidrive.click/embed/def", [], event)

        mock_selenium_cls.assert_called_once_with(user_agent=HEADERS["User-Agent"])
        assert driver.driver.get.call_count == 2

    @patch("scrapers.plugins.anroll.wait_for_media_url")
    @patch("scrapers.plugins.anroll.store_player_source")
    @patch("scrapers.plugins.anroll.SeleniumWebDriver")
    def test_close_quits_cached_browser_once(self, mock_selenium_cls, mock_store, mock_wait):
        mock_store.return_value = True
        mock_wait.return_value = ("https://googlevideo.com/videoplayback?id=abc", 0.1)
        driver = MagicMock()
        mock_selenium_cls.return_value = driver
        event = MagicMock()
        event.is_set.return_value = False

        self.scraper.search_player_src("https://anidrive.click/embed/abc", [], event)
        self.scraper.close()
        self.scraper.close()

        driver.close.assert_called_once()
        assert self.scraper._driver is None

    @patch("scrapers.plugins.anroll.wait_for_media_url")
    @patch("scrapers.plugins.anroll.store_player_source")
    @patch("scrapers.plugins.anroll.SeleniumWebDriver")
    def test_player_extraction_recreates_browser_after_failure(
        self, mock_selenium_cls, mock_store, mock_wait
    ):
        mock_store.return_value = True
        first = MagicMock()
        second = MagicMock()
        mock_selenium_cls.side_effect = [first, second]
        mock_wait.side_effect = [
            (None, 0.1),
            ("https://googlevideo.com/videoplayback?id=xyz", 0.1),
        ]
        event = MagicMock()
        event.is_set.return_value = False

        with pytest.raises(ValueError):
            self.scraper.search_player_src("https://anidrive.click/embed/abc", [], event)

        first.close.assert_called_once()

        self.scraper.search_player_src("https://anidrive.click/embed/def", [], event)

        assert mock_selenium_cls.call_count == 2
        assert self.scraper._driver is second

    @patch("scrapers.plugins.anroll.SeleniumWebDriver")
    def test_ensure_driver_recreates_crashed_session(self, mock_selenium_cls):
        class CrashingHandle:
            @property
            def window_handles(self):
                raise RuntimeError("browser crashed")

        dead = MagicMock()
        dead.driver = CrashingHandle()
        alive = MagicMock()
        mock_selenium_cls.side_effect = [dead, alive]

        assert self.scraper._ensure_driver() is dead
        assert self.scraper._ensure_driver() is alive

        dead.close.assert_called_once()
        assert mock_selenium_cls.call_count == 2


def test_extraction_user_agent_matches_mpv_user_agent():
    from utils.playback_hints import DEFAULT_STREAM_USER_AGENT

    assert HEADERS["User-Agent"] == DEFAULT_STREAM_USER_AGENT


@patch("scrapers.plugins.anroll.http_get_with_retry")
def test_filler_routes_keep_episode_numbers_and_ignore_other_seasons(mock_get):
    routes = [
        "filler-280",
        "filler-280-2",
        "episodio-58",
        "2-filler-57",
        "filler-57",
        "episodio-56",
    ]
    prefix = "/episodios/naruto-shippuden-"
    mock_get.return_value = _html_response(
        '<div class="episodes">'
        + "".join(f'<a href="{prefix}{route}/"></a>' for route in routes)
        + "</div>"
    )
    (batch,) = AnRoll().search_episodes(
        "Naruto Shippuden", "https://anroll.cc/animes/naruto-shippuden/", None
    )
    assert batch.titles == [f"Episódio {n}" for n in (56, 57, 58, 280)]
    assert batch.urls == [
        f"https://anroll.cc{prefix}{route}/"
        for route in ("episodio-56", "filler-57", "episodio-58", "filler-280")
    ]
