"""Loading progress updates for episode source searches."""

from typing import Any

from services.core import ui_bridge

__all__ = ["episode_progress_callback"]


def episode_progress_callback(metadata: dict[str, Any]) -> None:
    """Update the active loading spinner with partial episode-search progress."""
    total = metadata.get("total_sources", 0)
    completed = len(metadata.get("completed_sources", []))
    episode_count = metadata.get("episode_count", 0)
    ui_bridge.update_loading(
        f"Carregando episódios... {completed}/{total} fontes · {episode_count} episódios"
    )
