from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "ChronicleX"
XDG_APP_DIR_NAME = "chroniclex"
DEFAULT_DATABASE_FILENAME = "chroniclex.sqlite3"
CHRONICLEX_HOME_ENV = "CHRONICLEX_HOME"
CHRONICLEX_DB_ENV = "CHRONICLEX_DB"


def default_data_dir() -> Path:
    """Return the per-user runtime data directory for packaged/local runs."""

    configured_home = os.environ.get(CHRONICLEX_HOME_ENV)
    if configured_home:
        return Path(configured_home).expanduser()

    if sys.platform == "win32":
        windows_base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if windows_base:
            return Path(windows_base).expanduser() / APP_DIR_NAME

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME

    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    if xdg_data_home:
        return Path(xdg_data_home).expanduser() / XDG_APP_DIR_NAME

    return Path.home() / ".local" / "share" / XDG_APP_DIR_NAME


def default_database_path() -> Path:
    """Return the database path selected by env overrides or runtime defaults."""

    configured_database = os.environ.get(CHRONICLEX_DB_ENV)
    if configured_database:
        return Path(configured_database).expanduser()
    return default_data_dir() / DEFAULT_DATABASE_FILENAME


def default_log_dir() -> Path:
    """Return the directory for local runtime logs."""

    return default_data_dir() / "logs"
