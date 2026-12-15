"""Selenium imports must stay lazy until a browser operation actually runs."""

import os
import subprocess
import sys
import textwrap

BLOCK_SELENIUM = """
import sys

class BlockSelenium:
    def find_spec(self, name, path=None, target=None):
        if name == "selenium" or name.startswith("selenium."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

sys.meta_path.insert(0, BlockSelenium())
"""


def _run_without_selenium(tmp_path, script: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(tmp_path))
    for key in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        env[key] = str(tmp_path / key)
    full_script = BLOCK_SELENIUM + textwrap.dedent(script)
    result = subprocess.run(
        [sys.executable, "-c", full_script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result


def test_loading_plugins_does_not_import_selenium(tmp_path):
    result = _run_without_selenium(
        tmp_path,
        """
        import sys
        from scrapers.loader import discover_plugin_names, load_plugins

        names = discover_plugin_names()
        assert "anroll" in names
        registered = []
        load_plugins(registered.append)
        assert registered

        from manga_scrapers.loader import load_manga_plugins

        manga_plugins = load_manga_plugins()
        assert "mangalivre" in manga_plugins
        assert "mugiwaras" in manga_plugins
        assert not any(
            name == "selenium" or name.startswith("selenium.") for name in sys.modules
        )
        """,
    )
    assert result.returncode == 0


def test_ensure_anime_sources_does_not_import_selenium(tmp_path):
    result = _run_without_selenium(
        tmp_path,
        """
        import sys
        from services.core.startup import ensure_anime_sources
        from services.repository import rep

        ensure_anime_sources()
        assert rep.get_active_sources()
        assert not any(
            name == "selenium" or name.startswith("selenium.") for name in sys.modules
        )
        """,
    )
    assert result.returncode == 0


def test_browser_sources_without_selenium_raise_actionable_error(tmp_path):
    result = _run_without_selenium(
        tmp_path,
        """
        from threading import Event

        from manga_scrapers.plugins.mangalivre import MangaLivre
        from manga_scrapers.plugins.mugiwaras import MugiwarasOficial
        from scrapers.core.selenium_driver import SeleniumUnavailableError, SeleniumWebDriver
        from scrapers.plugins import utils
        from scrapers.plugins.anroll import AnRoll

        attempts = [
            lambda: SeleniumWebDriver(),
            lambda: MangaLivre().search_manga("one piece"),
            lambda: MugiwarasOficial().search_manga("one piece"),
            lambda: AnRoll().search_player_src(
                "https://anroll.io/53289/", [], Event()
            ),
        ]
        for attempt in attempts:
            try:
                attempt()
            except SeleniumUnavailableError as exc:
                message = str(exc)
                assert "pip install selenium" in message
                assert "Selenium" in message
            else:
                raise AssertionError("browser source should have failed without selenium")

        class EmptyResponse:
            status_code = 200
            text = ""

        utils.http_get_with_retry = lambda *args, **kwargs: EmptyResponse()
        utils.get_shared_http_client = lambda: object()
        try:
            utils.fetch_html("https://example.test/series")
        except SeleniumUnavailableError as exc:
            assert "pip install selenium" in str(exc)
        else:
            raise AssertionError("browser fallback should fail without selenium")
        """,
    )
    assert result.returncode == 0
