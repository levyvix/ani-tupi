"""Plugin loading stays lazy so startup does not import every scraper stack."""

import sys

from scrapers import loader


def test_load_plugins_defers_plugin_module_import(monkeypatch):
    module_name = "scrapers.plugins.sushianimes"
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    registered = []

    loader.load_plugins(registered.append, plugins=["sushianimes"])

    assert len(registered) == 1
    plugin = registered[0]
    assert plugin.name == "sushianimes"
    # Registering exposes the name without importing the scraper module.
    assert module_name not in sys.modules

    # The first attribute use resolves the real plugin and caches it.
    assert plugin.base_url == "https://sushianimes.com.br"
    assert module_name in sys.modules
    assert plugin._resolve() is plugin._resolve()


def test_lazy_plugin_allows_attribute_updates_without_breaking_proxy():
    plugin = loader.LazyPlugin("sushianimes")

    plugin.custom_attr = "value"

    assert plugin.custom_attr == "value"
    assert plugin._resolve().custom_attr == "value"
