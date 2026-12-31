"""Filesystem paths for persisted application state and configuration.

Kept free of Pydantic and settings imports so lightweight startup paths (for
example logging setup or the main menu) can resolve paths without building the
full settings model.
"""

import os
from pathlib import Path


def get_data_path() -> Path:
    """Get OS-specific data directory for ani-tupi.

    Returns:
        Path: user-local application data directory for the current platform
    """
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "ani-tupi"
    return Path.home() / ".local" / "state" / "ani-tupi"


def get_user_config_path() -> Path:
    """Get OS-specific user configuration directory for ani-tupi."""
    if os.name == "nt":
        return Path.home() / "AppData" / "Roaming" / "ani-tupi"
    return Path.home() / ".config" / "ani-tupi"


def get_user_settings_file() -> Path:
    """Get file path for persisted user settings overrides."""
    return get_user_config_path() / "settings.json"
