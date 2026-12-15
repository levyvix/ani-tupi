"""
Unit tests for anitube scraper episode ordering with ?ord=1 parameter.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from scrapers.plugins.anitube import AniTube


WP_POSTS_JSON = json.dumps(
    [
        {"title": {"rendered": "Mao"}, "link": "https://www.anitube.news/video/123/"},
    ]
)

HLS_PAGE_HTML = """
<html><body>
<script>
https://api.anivideo.net/videohls.php?d=https://cdn.example.com/mao/9.mp4
</script>
</body></html>
"""


def _response(html: str, status_code: int = 200, headers: dict | None = None) -> MagicMock:
    mock = MagicMock()
    mock.text = html
    mock.status_code = status_code
    mock.headers = headers or {}
    mock.raise_for_status = MagicMock()
    return mock


class TestAnitubeEpisodeOrdering:
    """Test anitube scraper's handling of ?ord=1 parameter for episode ordering."""

    def test_ord_parameter_appended_to_clean_url(self):
        """Verify that ?ord=1 is appended to URLs without existing query parameters."""
        scraper = AniTube()

        with patch("scrapers.plugins.anitube.http_get_with_retry") as mock_get:
            mock_get.return_value = _response("<html></html>")

            # Call search_episodes with a clean URL
            base_url = "https://www.anitube.news/video/1030751/"
            scraper.search_episodes("Test Anime", base_url, None)

            # Verify that driver.fetch was called with the URL + ?ord=1
            expected_url = "https://www.anitube.news/video/1030751/?ord=1"
            mock_get.assert_called_once()
            assert mock_get.call_args.args[0] == expected_url

    def test_ord_parameter_appended_with_ampersand_to_existing_params(self):
        """Verify that ?ord=1 is appended with & when URL has existing query params."""
        scraper = AniTube()

        with patch("scrapers.plugins.anitube.http_get_with_retry") as mock_get:
            mock_get.return_value = _response("<html></html>")

            # Call search_episodes with a URL that already has query params
            base_url = "https://www.anitube.news/video/1030751/?existing=param"
            scraper.search_episodes("Test Anime", base_url, None)

            # Verify that driver.fetch was called with & separator
            expected_url = "https://www.anitube.news/video/1030751/?existing=param&ord=1"
            mock_get.assert_called_once()
            assert mock_get.call_args.args[0] == expected_url

    def test_episode_extraction_works_with_ord_parameter(self):
        """Verify that episode extraction still works correctly with ?ord=1."""
        scraper = AniTube()

        with patch("scrapers.plugins.anitube.http_get_with_retry") as mock_get:
            mock_get.return_value = _response(
                """
                <html><body>
                    <a href="https://www.anitube.news/video/123/episode-1" title="Test Anime – Episódio 1"></a>
                    <a href="https://www.anitube.news/video/123/episode-2" title="Test Anime – Episódio 2"></a>
                </body></html>
                """
            )

            # Call search_episodes
            base_url = "https://www.anitube.news/video/123/"
            result = scraper.search_episodes("Test Anime", base_url, None)

            # Verify that episodes were extracted and returned
            assert len(result) == 1
            assert isinstance(result[0].titles, list)
            assert isinstance(result[0].urls, list)
            assert len(result[0].titles) == 2  # 2 episodes
            assert len(result[0].urls) == 2  # 2 episodes

    def test_episode_extraction_does_not_filter_by_anime_title(self):
        """Verify that valid episode links are kept even when title formatting differs."""
        scraper = AniTube()

        with patch("scrapers.plugins.anitube.http_get_with_retry") as mock_get:
            mock_get.return_value = _response(
                """
                <html><body>
                    <a href="https://www.anitube.zip/video/1054054/" title="Yomi no Tsugai (Dublado) – Episódio 01"></a>
                </body></html>
                """
            )

            result = scraper.search_episodes(
                "Yomi no Tsugai Dublado", "https://www.anitube.zip/video/1054051/", None
            )

            assert len(result) == 1
            assert result[0].titles == ["Yomi no Tsugai (Dublado) – Episódio 01"]
            assert result[0].urls == ["https://www.anitube.zip/video/1054054/"]
            assert result[0].source == "anitube"

    def test_no_episode_links_returns_empty_list(self):
        scraper = AniTube()

        with patch("scrapers.plugins.anitube.http_get_with_retry") as mock_get:
            mock_get.return_value = _response("<html><body>No episodes</body></html>")
            assert scraper.search_episodes("Test Anime", "https://anitube.test/anime", None) == []


class TestAnitubeSearchAnimeAndPlayer:
    def setup_method(self):
        self.scraper = AniTube()

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_anime_returns_results(self, mock_get):
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {"title": {"rendered": "Mao"}, "link": "https://www.anitube.news/video/123/"},
        ]
        mock_get.return_value = mock_response

        results = self.scraper.search_anime("mao")

        assert any(r.title == "Mao" for r in results)
        assert all(r.source == "anitube" for r in results)

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_anime_skips_invalid_json_payload(self, mock_get):
        response = MagicMock()
        response.json.side_effect = ValueError("not JSON")
        mock_get.return_value = response

        assert self.scraper.search_anime("mao") == []

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_anime_skips_malformed_post_entries(self, mock_get):
        response = MagicMock()
        response.json.return_value = [
            None,
            {"title": {"rendered": "Mao"}, "link": "https://anitube.test/mao"},
        ]
        mock_get.return_value = response

        results = self.scraper.search_anime("mao")

        assert any(result.title == "Mao" for result in results)

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_extracts_hls_url(self, mock_get):
        hls_html = (
            "<html><body><script>"
            "src='https://api.anivideo.net/videohls.php?d=https%3A%2F%2Fcdn.example.com%2Fmao%2F9.mp4'"
            "</script></body></html>"
        )
        mock_get.return_value = _response(hls_html)
        container = []
        event = MagicMock()
        event.is_set.return_value = False

        self.scraper.search_player_src("https://www.anitube.news/video/123/1/", container, event)

        assert len(container) == 1
        assert container[0].endswith(".m3u8") or "cdn.example.com" in container[0]

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_collects_hls_candidate(self, mock_get):
        episode_html = """
        <html><body>
          <script>https://api.anivideo.net/videohls.php?d=https%3A%2F%2Fcdn.example.com%2Fmao%2F9.mp4</script>
        </body></html>
        """

        mock_get.return_value = _response(episode_html)

        container = []
        event = MagicMock()
        self.scraper.search_player_src("https://www.anitube.news/video/123/1/", container, event)

        assert container == [
            "https://cdn.example.com/mao/9.mp4/index.m3u8",
        ]

    @patch("scrapers.plugins.anitube.resolve_blogger_token")
    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_resolves_iframe_players_in_order(self, mock_get, mock_blogger):
        from pathlib import Path

        fixture = (
            Path(__file__).resolve().parents[1] / "fixtures" / "anitube_episode.html"
        ).read_text()
        cdn_player = (
            '<script>jwplayer("v").setup({sources: [{file: '
            '"https:\\/\\/cdn-sv01.maximaimg.online\\/stream\\/j\\/anime\\/05.mp4\\/index.m3u8"}]});</script>'
        )
        episode_url = "https://www.anitube.zip/video/1042682/"

        def fake_get(url, **kwargs):
            if url == episode_url:
                return _response(fixture)
            if "api.anivideo.net/cdn/" in url:
                assert kwargs["headers"]["Sec-Fetch-Dest"] == "iframe"
                return _response(cdn_player)
            raise AssertionError(f"Blogger fallback should not be fetched: {url}")

        mock_get.side_effect = fake_get
        container = []
        event = MagicMock()

        self.scraper.search_player_src(episode_url, container, event)

        assert container == [
            "https://cdn-sv01.maximaimg.online/stream/j/anime/05.mp4/index.m3u8",
        ]
        mock_blogger.assert_not_called()

    @patch("scrapers.plugins.anitube.resolve_blogger_token")
    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_prefers_cdn_when_blogger_comes_first(self, mock_get, mock_blogger):
        episode_html = (
            '<iframe src="https://www.anitube.zip/proxy/0/1/bg.mp4"></iframe>'
            '<iframe src="https://api.anivideo.net/cdn/v1.ok"></iframe>'
        )
        cdn_player = '<script>file: "https:\\/\\/cdn.example.com\\/05.mp4\\/index.m3u8"</script>'

        def fake_get(url, **kwargs):
            if url == "https://www.anitube.zip/video/1/":
                return _response(episode_html)
            if "api.anivideo.net/cdn/" in url:
                return _response(cdn_player)
            raise AssertionError(f"Blogger fallback should not be fetched: {url}")

        mock_get.side_effect = fake_get
        container = []

        self.scraper.search_player_src("https://www.anitube.zip/video/1/", container, MagicMock())

        assert container == ["https://cdn.example.com/05.mp4/index.m3u8"]
        mock_blogger.assert_not_called()

    @patch("scrapers.plugins.anitube.resolve_blogger_token")
    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_skips_failing_iframe(self, mock_get, mock_blogger):
        import httpx

        episode_html = (
            '<iframe src="https://api.anivideo.net/cdn/v1.broken"></iframe>'
            '<iframe src="https://www.anitube.zip/proxy/0/1/bg.mp4"></iframe>'
        )
        blogger_player = '<iframe src="https://www.blogger.com/video.g?token=tok"></iframe>'

        def fake_get(url, **kwargs):
            if url == "https://www.anitube.zip/video/1/":
                return _response(episode_html)
            if "api.anivideo.net/cdn/" in url:
                raise httpx.ConnectError("boom")
            return _response(blogger_player)

        mock_get.side_effect = fake_get
        mock_blogger.return_value = "https://googlevideo.com/videoplayback?itag=22"
        container = []

        self.scraper.search_player_src("https://www.anitube.zip/video/1/", container, MagicMock())

        assert container == ["https://googlevideo.com/videoplayback?itag=22"]

    @patch("scrapers.plugins.anitube.resolve_blogger_token")
    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_keeps_hls_when_blogger_fails(self, mock_get, mock_blogger):
        episode_html = (
            '<iframe src="https://api.anivideo.net/cdn/v1.ok"></iframe>'
            '<iframe src="https://www.anitube.zip/proxy/0/1/bg.mp4"></iframe>'
        )
        cdn_player = '<script>file: "https:\\/\\/cdn.example.com\\/05.mp4\\/index.m3u8"</script>'
        blogger_player = '<iframe src="https://www.blogger.com/video.g?token=tok"></iframe>'

        def fake_get(url, **kwargs):
            if url == "https://www.anitube.zip/video/1/":
                return _response(episode_html)
            if "api.anivideo.net/cdn/" in url:
                return _response(cdn_player)
            return _response(blogger_player)

        mock_get.side_effect = fake_get
        mock_blogger.side_effect = ValueError("resolver failed")
        container = []

        self.scraper.search_player_src("https://www.anitube.zip/video/1/", container, MagicMock())

        assert container == ["https://cdn.example.com/05.mp4/index.m3u8"]

    @patch("scrapers.plugins.anitube.http_get_with_retry")
    def test_search_player_src_raises_when_no_player_found(self, mock_get):
        mock_get.return_value = _response("<html><body>no players</body></html>")

        with pytest.raises(Exception, match="No playable video source found"):
            self.scraper.search_player_src("https://www.anitube.zip/video/1/", [], MagicMock())


def test_anitube_is_discovered_and_loads():
    from scrapers.loader import discover_plugin_names, load_plugins

    assert "anitube" in discover_plugin_names()
    instances = []
    load_plugins(instances.append, plugins=["anitube"])
    assert [instance.name for instance in instances] == ["anitube"]
