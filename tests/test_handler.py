"""Handler: clipboard text -> launch plan, end to end with launch stubbed."""

import json
import logging

import pytest

import src.app as app
from src.config import DEFAULT_SOURCE_APPS

from tests.conftest import windows_only


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "knowledge").mkdir(parents=True)
    (home / "knowledge" / "a.txt").write_text("x", encoding="utf-8")
    (home / "knowledge" / "run.bat").write_text("x", encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"allowed_roots": ["~/knowledge"], "source_apps": []}), encoding="utf-8"
    )
    monkeypatch.setattr(app, "obsidian_config_path", lambda: tmp_path / "none.json")
    launched = []
    monkeypatch.setattr(app, "launch", launched.append)
    return home, config, launched


def test_allowed_file_is_launched(env):
    home, config, launched = env
    app.Handler(config, home)("~/knowledge/a.txt")
    assert [p.arg for p in launched] == [str(home / "knowledge" / "a.txt")]


@windows_only
def test_executable_is_revealed(env):
    home, config, launched = env
    app.Handler(config, home)("~/knowledge/run.bat")
    assert launched[0].arg[0].lower().endswith("explorer.exe")
    assert launched[0].arg[1] == "/select,"


def test_plain_text_and_missing_files_do_nothing(env):
    home, config, launched = env
    handler = app.Handler(config, home)
    handler("hello")
    handler("~/knowledge/missing.txt")
    handler("~/elsewhere.txt")
    assert launched == []


def test_paused_does_nothing(env):
    home, config, launched = env
    handler = app.Handler(config, home)
    handler.paused.set()
    handler("~/knowledge/a.txt")
    assert launched == []


def test_burst_of_same_text_launches_once(env):
    home, config, launched = env
    handler = app.Handler(config, home)
    handler("~/knowledge/a.txt")
    handler("~/knowledge/a.txt")
    assert len(launched) == 1


def test_config_change_is_picked_up(env):
    home, config, launched = env
    handler = app.Handler(config, home)
    handler("https://example.com")
    assert len(launched) == 1
    config.write_text(
        json.dumps({"allowed_roots": ["~/knowledge"], "open_urls": False}),
        encoding="utf-8",
    )
    import os

    stat = config.stat()
    os.utime(config, (stat.st_atime, stat.st_mtime + 10))
    handler("https://example.org")
    assert len(launched) == 1


def test_launch_error_is_swallowed(env, monkeypatch):
    home, config, _ = env

    def boom(_plan):
        raise OSError("no association")

    monkeypatch.setattr(app, "launch", boom)
    app.Handler(config, home)("~/knowledge/a.txt")


def use_terminal_only(config):
    config.write_text(
        json.dumps({"allowed_roots": ["~/knowledge"], "source_apps": ["windowsterminal.exe"]}),
        encoding="utf-8",
    )


def test_copy_from_other_app_is_ignored(env):
    home, config, launched = env
    use_terminal_only(config)
    handler = app.Handler(config, home)
    handler("~/knowledge/a.txt", "chrome.exe")
    handler("https://example.com", "slack.exe")
    assert launched == []


def test_copy_from_terminal_opens(env):
    home, config, launched = env
    use_terminal_only(config)
    app.Handler(config, home)("~/knowledge/a.txt", "WindowsTerminal.exe")
    assert len(launched) == 1


@pytest.fixture
def log_file(tmp_path):
    root = logging.getLogger()
    previous_level = root.level
    path = app.setup_logging(tmp_path)
    handler = root.handlers[-1]
    try:
        yield path
    finally:
        root.removeHandler(handler)
        handler.close()
        root.setLevel(previous_level)


def test_log_omits_targets_even_on_rejection_and_launch_error(env, monkeypatch, log_file):
    home, config, launched = env
    use_terminal_only(config)
    handler = app.Handler(config, home)
    source = "windowsterminal.exe"
    signed = "https://example.com/?token=private123"
    handler(signed, "chrome.exe")
    handler(signed, source)
    handler("~/knowledge/absent.txt", source)

    def fail(plan):
        raise OSError(f"cannot open {plan.arg}")

    monkeypatch.setattr(app, "launch", fail)
    handler("~/knowledge/a.txt", source)
    config.write_text("{", encoding="utf-8")
    app.Handler(config, home)(signed, source)
    assert [p.arg for p in launched] == [signed]
    log = log_file.read_text(encoding="utf-8")
    assert "ignored" in log and "rejected" in log and "no valid settings" in log
    assert "launch failed" in log and source in log
    for secret in ("example.com", "private123", "knowledge", "absent.txt", "a.txt", str(home)):
        assert secret not in log


def test_dedup_uses_the_line_and_the_launch_method(env):
    home, config, launched = env
    (home / "knowledge" / "app.py").write_text("pass", encoding="utf-8")
    handler = app.Handler(config, home)
    for suffix in (":42", ":43", "#L43", ""):
        handler("~/knowledge/app.py" + suffix)
    assert len(launched) == 3
    assert launched[0].arg.endswith(":42")
    assert launched[1].arg.endswith(":43")
    assert launched[2].kind in ("exec", "reveal")


def test_missing_config_on_reload_blocks_and_recovers(env):
    home, config, launched = env
    source = DEFAULT_SOURCE_APPS[0]
    (home / "private.txt").write_text("x", encoding="utf-8")
    config.write_text(json.dumps({"open_urls": False, "allowed_roots": ["~/knowledge"]}))
    handler = app.Handler(config, home)
    saved = config.with_suffix(".saved")
    config.rename(saved)
    handler("https://example.com", source)
    handler("~/private.txt", source)
    handler("~/knowledge/a.txt", source)
    assert not config.exists()
    assert launched == []
    config.write_text('{"open_urls": true}', encoding="utf-8")
    handler("https://example.com", source)
    assert launched[-1].arg == "https://example.com"


def test_broken_initial_config_is_not_recreated_on_reload(env):
    home, config, launched = env
    config.write_text("{", encoding="utf-8")
    handler = app.Handler(config, home)
    config.rename(config.with_suffix(".saved"))
    handler("https://example.com", DEFAULT_SOURCE_APPS[0])
    assert not config.exists() and not launched


def test_failed_initial_creation_opens_nothing(env):
    home, config, launched = env
    # A regular file blocks directory creation even when tests run as root.
    handler = app.Handler(config / "nested.json", home)
    handler("https://example.com", DEFAULT_SOURCE_APPS[0])
    assert not launched


def test_url_wrapping_requires_explicit_opt_in(env):
    home, config, launched = env
    text = "https://example.com/\nnext123"
    app.Handler(config, home)(text)
    assert not launched
    config.write_text('{"source_apps": [], "allow_wrapped_urls": true}', encoding="utf-8")
    app.Handler(config, home)(text)
    assert [p.arg for p in launched] == ["https://example.com/next123"]


def test_notice_groups_rejections_without_copied_paths(env):
    home, config, launched = env
    handler = app.Handler(config, home)
    secret = home / "private-identity.txt"
    secret.touch()
    handler(str(secret))
    handler(str(secret))
    assert "allowed_roots" in handler.recent_notice()
    assert "2件" in handler.recent_notice()
    assert "private" not in handler.recent_notice()
    handler("~/knowledge/a.txt")
    handler("~/knowledge/a.txt")
    assert len(launched) == 1
    assert "重複" in handler.recent_notice()
    assert "allowed_roots" in handler.recent_notice()


def test_tray_reason_action_with_and_without_notifications(env):
    from unittest.mock import MagicMock
    home, config, _ = env
    tray = MagicMock()
    handler = app.Handler(config, home)
    handler("~/knowledge/missing.txt")
    app.run_tray(handler, None, config, home / "app.log", pystray=tray)
    reason = tray.MenuItem.call_args_list[1].args[1]
    icon = MagicMock(HAS_NOTIFICATION=True)
    reason(icon, None)
    assert "見つかりません" in icon.notify.call_args.args[0]
    icon.HAS_NOTIFICATION = False
    reason(icon, None)
    assert "見つかりません" in icon.title
    assert "missing.txt" not in icon.title


def test_paused_once_and_expiry(env, monkeypatch):
    home, config, launched = env
    handler = app.Handler(config, home)
    handler.toggle_pause()
    now = 100
    monkeypatch.setattr(app.time, "monotonic", lambda: now)
    handler.arm_once()
    handler("~/knowledge/missing.txt")
    assert handler.waiting_once()
    handler("~/knowledge/a.txt")
    handler("https://example.org")
    assert len(launched) == 1 and handler.paused.is_set()
    handler.arm_once()
    now += 60
    handler("https://example.com")
    assert len(launched) == 1 and not handler.waiting_once()


def test_invalid_settings_suspend_until_next_save(env, monkeypatch):
    import os
    from unittest.mock import Mock

    home, config, launched = env
    handler = app.Handler(config, home)
    changed = Mock()
    handler.on_status_change = changed
    read = Mock(wraps=app.load_config)
    monkeypatch.setattr(app, "load_config", read)
    base = config.stat().st_mtime
    config.write_text("{")
    os.utime(config, (base, base + 5))
    for _ in range(100):
        handler("~/knowledge/a.txt")
    assert read.call_count == 1
    assert "停止" in handler.tray_status() and not launched
    config.write_text('{"allowed_roots": [], "source_apps": [], "open_urls": true}')
    os.utime(config, (base, base + 10))
    handler("~/knowledge/a.txt")
    handler("https://example.com")
    assert [plan.arg for plan in launched] == ["https://example.com"]
    assert read.call_count == 2 and changed.call_count == 2
