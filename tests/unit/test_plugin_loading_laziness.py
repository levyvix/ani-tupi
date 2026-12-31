"""Plugin loading stays lazy so startup does not import every scraper stack."""

import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace

from scrapers import loader


def _run_fresh(tmp_path, script: str) -> None:
    env = dict(os.environ, HOME=str(tmp_path))
    for key in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        env[key] = str(tmp_path / key)
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_load_plugins_defers_plugin_module_import(tmp_path):
    _run_fresh(
        tmp_path,
        """
        import sys
        from scrapers.loader import load_plugins

        registered = []
        load_plugins(registered.append, plugins=["sushianimes"])

        assert len(registered) == 1
        plugin = registered[0]
        assert plugin.name == "sushianimes"
        assert "scrapers.plugins.sushianimes" not in sys.modules
        assert "httpx" not in sys.modules
        assert "bs4" not in sys.modules

        assert plugin.base_url == "https://sushianimes.com.br"
        assert "scrapers.plugins.sushianimes" in sys.modules
        assert plugin._resolve() is plugin._resolve()
        """,
    )


def test_lazy_plugin_resolves_once_and_forwards_attribute_updates(monkeypatch):
    imports = []
    instance = SimpleNamespace(name="demo", value=1)
    fake_module = SimpleNamespace(load=lambda register: register(instance))

    def fake_import(name: str):
        imports.append(name)
        return fake_module

    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=fake_import))
    plugin = loader.LazyPlugin("demo")

    assert plugin.name == "demo"
    assert imports == []

    plugin.custom_attr = "value"

    assert imports == ["scrapers.plugins.demo"]
    assert plugin.value == 1
    assert plugin.custom_attr == "value"
    assert plugin._resolve() is instance
    assert imports == ["scrapers.plugins.demo"]
