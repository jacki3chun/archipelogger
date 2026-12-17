"""Where settings and bundled files live, for both the source checkout and the .exe."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "archipelogger"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def default_config_path() -> Path:
    """config.toml in the current folder when run from source; %APPDATA%\\archipelogger for the .exe."""
    if not is_frozen():
        return Path("config.toml")
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_DIR_NAME / "config.toml"


def resource_path(relative: str) -> Path:
    """A file shipped inside the package (works inside a PyInstaller bundle too)."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / "archipelogger" / relative
