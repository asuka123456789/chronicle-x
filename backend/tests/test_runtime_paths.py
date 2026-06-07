from __future__ import annotations

from chroniclex import runtime_paths
from chroniclex.settings import Settings


def test_default_database_path_prefers_explicit_database(monkeypatch, tmp_path) -> None:
    explicit_database = tmp_path / "explicit.sqlite3"
    runtime_home = tmp_path / "runtime-home"
    monkeypatch.setenv("CHRONICLEX_DB", str(explicit_database))
    monkeypatch.setenv("CHRONICLEX_HOME", str(runtime_home))

    assert runtime_paths.default_database_path() == explicit_database
    assert Settings.from_environment().database_path == explicit_database


def test_default_database_path_uses_runtime_home(monkeypatch, tmp_path) -> None:
    runtime_home = tmp_path / "runtime-home"
    monkeypatch.delenv("CHRONICLEX_DB", raising=False)
    monkeypatch.setenv("CHRONICLEX_HOME", str(runtime_home))

    expected_database = runtime_home / "chroniclex.sqlite3"

    assert runtime_paths.default_data_dir() == runtime_home
    assert runtime_paths.default_database_path() == expected_database
    assert runtime_paths.default_log_dir() == runtime_home / "logs"
    assert Settings.from_environment().database_path == expected_database


def test_default_data_dir_uses_windows_local_app_data(monkeypatch, tmp_path) -> None:
    local_app_data = tmp_path / "LocalAppData"
    monkeypatch.delenv("CHRONICLEX_DB", raising=False)
    monkeypatch.delenv("CHRONICLEX_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(runtime_paths.sys, "platform", "win32")

    assert runtime_paths.default_data_dir() == local_app_data / "ChronicleX"
    assert (
        runtime_paths.default_database_path()
        == local_app_data / "ChronicleX" / "chroniclex.sqlite3"
    )


def test_default_data_dir_uses_xdg_data_home(monkeypatch, tmp_path) -> None:
    xdg_data_home = tmp_path / "xdg-data"
    monkeypatch.delenv("CHRONICLEX_DB", raising=False)
    monkeypatch.delenv("CHRONICLEX_HOME", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data_home))
    monkeypatch.setattr(runtime_paths.sys, "platform", "linux")

    assert runtime_paths.default_data_dir() == xdg_data_home / "chroniclex"
    assert (
        runtime_paths.default_database_path()
        == xdg_data_home / "chroniclex" / "chroniclex.sqlite3"
    )
