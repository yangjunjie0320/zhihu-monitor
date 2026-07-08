from datetime import timedelta

from src.state import StateStore
from src.timeutil import now_beijing


def _store(tmp_path):
    return StateStore(tmp_path / "state.json")


def test_errors_deduplicated_and_persisted(tmp_path):
    state = _store(tmp_path)
    state.add_error("u", "boom")
    state.add_error("u", "boom")
    state.add_error("u", "other")
    assert state.get_errors("u") == ["boom", "other"]
    # Reload from disk
    assert _store(tmp_path).get_errors("u") == ["boom", "other"]


def test_errors_expire_after_24h(tmp_path):
    state = _store(tmp_path)
    old = (now_beijing() - timedelta(hours=25)).isoformat()
    state._user("u")["errors"] = [{"time": old, "message": "stale"}]
    assert state.get_errors("u") == []


def test_auth_failure_debounce_counter(tmp_path):
    state = _store(tmp_path)
    assert state.bump_auth_failures("u") == 1
    assert state.bump_auth_failures("u") == 2
    state.reset_auth_failures("u")
    assert state.get_auth_failures("u") == 0


def test_stale_auth_counter_resets(tmp_path):
    state = _store(tmp_path)
    state._user("u")["auth_failures"] = {
        "count": 5,
        "updated": (now_beijing() - timedelta(hours=25)).isoformat(),
    }
    assert state.get_auth_failures("u") == 0


def test_silence_reminder_requires_prior_content(tmp_path):
    state = _store(tmp_path)
    assert not state.should_send_silence_reminder("u", 72)
    state._user("u")["last_new_content"] = (now_beijing() - timedelta(hours=73)).isoformat()
    assert state.should_send_silence_reminder("u", 72)
    state.set_last_new_content("u")
    assert not state.should_send_silence_reminder("u", 72)


def test_error_report_rate_limit(tmp_path):
    state = _store(tmp_path)
    assert not state.should_send_error_report("u", 24)  # no errors yet
    state.add_error("u", "boom")
    assert state.should_send_error_report("u", 24)
    state.set_last_error_report("u")
    assert not state.should_send_error_report("u", 24)


def test_cookie_reminder_rate_limit(tmp_path):
    state = _store(tmp_path)
    assert state.should_send_cookie_reminder(5)
    state.set_last_cookie_reminder()
    assert not state.should_send_cookie_reminder(5)


def test_corrupt_state_file_starts_fresh(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    state = StateStore(path)
    assert state.get_errors("u") == []
