import importlib
import threading
from os import listdir
from os.path import abspath, dirname, isfile, join


def get_resource_path(relative_path: str) -> str:
    """Get the path to resources relative to this loader."""

    return join(dirname(abspath(__file__)), relative_path)


def discover_plugin_names() -> list[str]:
    """Scan the ``plugins/`` directory for available scraper plugin names.

    Excludes system modules (``__init__.py``, ``utils.py``) and returns the
    plugin module names (without the ``.py`` suffix), sorted alphabetically.

    Returns:
        Sorted list of plugin names (e.g. ``["animefire", "sushianimes"]``).
    """
    path = get_resource_path("plugins/")
    system = {"__init__.py", "utils.py"}
    names = [
        file[:-3]
        for file in listdir(path)
        if isfile(join(path, file)) and file.endswith(".py") and file not in system
    ]
    return sorted(names)


class LazyPlugin:
    """Defer importing a plugin module and building its instance until use.

    Plugin modules import HTTP/HTML/browser helpers at module scope. Loading
    every module up front made plugin registration pay that import cost even
    for flows that only list sources or serve cached results. This proxy
    exposes the plugin's ``name`` immediately and resolves the real instance on
    first attribute access, preserving the original plugin contract.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._instance = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._name

    def _resolve(self):
        instance = self._instance
        if instance is not None:
            return instance
        with self._lock:
            instance = self._instance
            if instance is None:
                module = importlib.import_module(f"scrapers.plugins.{self._name}")
                registered: list = []
                module.load(registered.append)
                if len(registered) != 1:
                    raise RuntimeError(
                        f"Plugin '{self._name}' registered {len(registered)} instances"
                    )
                instance = registered[0]
                self._instance = instance
        return instance

    def __getattr__(self, attr: str):
        return getattr(self._resolve(), attr)

    def __setattr__(self, attr: str, value) -> None:
        if attr.startswith("_"):
            object.__setattr__(self, attr, value)
            return
        setattr(self._resolve(), attr, value)

    def __repr__(self) -> str:
        return f"LazyPlugin({self._name!r})"


def load_plugins(register, plugins: list[str] | None = None) -> None:
    """Load anime scraper plugins based on configured preferences.

    Respects plugin priority order from preferences if configured.
    Plugins are loaded in priority order (highest priority first).

    Args:
        register: Callback each plugin uses to register itself (e.g. ``rep.register``).
                  Injected so plugins stay pure adapters, free of service imports.
        plugins: Optional list of specific plugins to load (overrides preferences)
                 If None, loads all plugins except disabled ones
    """

    available_plugins = discover_plugin_names()

    if plugins is None:
        from models.config import settings

        disabled_plugins = set(settings.plugins.disabled_plugins)
        enabled_plugins = [plugin for plugin in available_plugins if plugin not in disabled_plugins]

        priority_order = settings.plugins.priority_order
        if priority_order:
            priority_index = {plugin: index for index, plugin in enumerate(priority_order)}

            def priority_key(plugin):
                return (0, priority_index[plugin]) if plugin in priority_index else (1, plugin)

            plugins = sorted(enabled_plugins, key=priority_key)
        else:
            plugins = enabled_plugins

    for plugin in plugins:
        register(LazyPlugin(plugin))
