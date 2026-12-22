"""Run the real extractor child against a fake HOME and a fake `security` command."""

import os
import sqlite3
import time

import pytest

from src import cookie_refresh
from src.config import Settings
from src.models import MonitorTarget


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(cookie_refresh, "_last_refresh", None)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("old", encoding="utf-8")
    return Settings(
        targets=(MonitorTarget("u", ("oc_1",)),),
        cookie_file=cookie_file, data_dir=tmp_path / "data", log_dir=tmp_path / "logs",
    )


def _fake_chrome(tmp_path, *, plain_z_c0=False):
    profile = tmp_path / "home/Library/Application Support/Google/Chrome/Default"
    profile.mkdir(parents=True)
    db = sqlite3.connect(profile / "Cookies")
    db.execute("CREATE TABLE meta (key TEXT, value TEXT)")
    db.execute("INSERT INTO meta VALUES ('version', '20')")
    db.execute(
        "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB,"
        " path TEXT, expires_utc INTEGER, is_secure INTEGER)"
    )
    value, encrypted = ("tok", b"") if plain_z_c0 else ("", b"v10" + b"x" * 16)
    db.execute(
        "INSERT INTO cookies VALUES ('.zhihu.com', 'z_c0', ?, ?, '/', 13457891834295212, 1)",
        (value, encrypted),
    )
    db.commit()
    db.close()


def _fake_security(tmp_path, monkeypatch, body):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "security"
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_success_writes_cookie_file(settings, tmp_path, monkeypatch):
    _fake_chrome(tmp_path, plain_z_c0=True)
    _fake_security(tmp_path, monkeypatch, "echo pw")
    result = await cookie_refresh.refresh_from_chrome(settings)
    assert result.ok, result
    assert "z_c0\ttok" in settings.cookie_file.read_text(encoding="utf-8")
    # Second call inside the interval is throttled, not a failure
    assert await cookie_refresh.refresh_from_chrome(settings) is None


async def test_pending_keychain_dialog_is_killed(settings, tmp_path, monkeypatch):
    # The 2026-12-22 outage: `security` never returns
    _fake_chrome(tmp_path)
    pid_file = tmp_path / "pid"
    _fake_security(tmp_path, monkeypatch, f'echo $$ > "{pid_file}"\nexec sleep 300')
    monkeypatch.setattr(cookie_refresh, "_EXTRACT_TIMEOUT_SECONDS", 5)

    result = await cookie_refresh.refresh_from_chrome(settings)

    assert result.reason == "keychain_timeout"
    assert settings.cookie_file.read_text(encoding="utf-8") == "old"
    pid = int(pid_file.read_text())  # proves the grandchild had really started
    deadline = time.monotonic() + 3
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)


async def test_refused_keychain_is_not_reported_as_logged_out(settings, tmp_path, monkeypatch):
    _fake_chrome(tmp_path)
    _fake_security(tmp_path, monkeypatch, "exit 36")
    result = await cookie_refresh.refresh_from_chrome(settings)
    assert result.reason == "keychain_denied"


async def test_logged_out_and_missing_chrome(settings, tmp_path, monkeypatch):
    _fake_security(tmp_path, monkeypatch, "echo pw")
    result = await cookie_refresh.refresh_from_chrome(settings)
    assert result.reason == "no_chrome"

    _fake_chrome(tmp_path)  # undecryptable z_c0 with a readable Keychain
    monkeypatch.setattr(cookie_refresh, "_last_refresh", None)
    result = await cookie_refresh.refresh_from_chrome(settings)
    assert result.reason == "not_logged_in"


async def test_crashing_extractor_is_an_error(settings, monkeypatch):
    monkeypatch.setattr(
        cookie_refresh, "_extract_command", lambda _: ["/bin/sh", "-c", "echo oops >&2; exit 3"]
    )
    result = await cookie_refresh.refresh_from_chrome(settings)
    assert result.reason == "error"
    assert "oops" in result.detail
