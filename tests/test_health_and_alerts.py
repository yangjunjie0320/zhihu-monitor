import json
from datetime import timedelta

import httpx
import pytest

import main
from src import card, pipeline
from src.config import Settings
from src.cookie_refresh import RefreshResult
from src.health import HealthStore
from src.models import MonitorTarget
from src.pipeline import Pipeline, RoundResult
from src.selfcheck import find_problems
from src.timeutil import now_beijing

COOKIES = "# Netscape HTTP Cookie File\n.zhihu.com\tTRUE\t/\tTRUE\t4000000000\tz_c0\ttok\n"


class FakeSender:
    def __init__(self):
        self.titles = []
        self.up = True

    async def send(self, chat_ids, payload):
        if not self.up:
            return 0
        self.titles.append(card.card_title(payload))
        return len(chat_ids)


@pytest.fixture
def env(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(COOKIES, encoding="utf-8")
    settings = Settings(
        targets=(MonitorTarget("u", ("oc_1",)),),
        cookie_file=cookie_file, data_dir=tmp_path / "data", log_dir=tmp_path / "logs",
        app_id="a", app_secret="s", cookie_refresh_enabled=False,
    )
    return settings, FakeSender()


def _pipeline(settings, sender, handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Pipeline(settings, http, sender)


def _ok(request):
    return httpx.Response(200, json={"data": [], "paging": {"is_end": True}})


def _timeout(request):
    raise httpx.ConnectTimeout("", request=request)


async def test_healthy_round(env):
    result = await _pipeline(*env, _ok).run_once()
    assert result.status == "healthy"
    assert (result.attempted, result.failed) == (3, 0)


async def test_outage_alerts_once_after_threshold(env):
    settings, sender = env
    p = _pipeline(settings, sender, _timeout)
    results = [await p.run_once() for _ in range(5)]
    assert sender.titles == ["[ERROR] 知乎抓取中断"]
    assert {r.status for r in results} == {"degraded"}
    assert "ConnectTimeout" in results[-1].last_error


async def test_undelivered_outage_alert_is_retried(env):
    settings, sender = env
    p = _pipeline(settings, sender, _timeout)
    sender.up = False
    for _ in range(4):
        await p.run_once()
    sender.up = True
    await p.run_once()
    assert sender.titles == ["[ERROR] 知乎抓取中断"]


async def test_partial_failure_is_degraded_but_not_an_outage(env):
    settings, sender = env

    def handler(request):
        return _timeout(request) if "/pins" in request.url.path else _ok(request)

    p = _pipeline(settings, sender, handler)
    results = [await p.run_once() for _ in range(4)]
    assert results[-1].status == "degraded"
    assert sender.titles == []


async def test_auth_failure_sends_cookie_card_only(env):
    settings, sender = env
    p = _pipeline(settings, sender, lambda r: httpx.Response(401))
    for _ in range(4):
        await p.run_once()
    assert "[ERROR] 知乎抓取中断" not in sender.titles
    assert "[COOKIE] Cookie 已过期" in sender.titles


async def test_no_heartbeat_while_fetching_fails(env):
    settings, sender = env
    old = (now_beijing() - timedelta(hours=100)).isoformat()
    p = _pipeline(settings, sender, _timeout)
    p._state._user("u")["last_new_content"] = old
    await p.run_once()
    assert sender.titles == []

    p = _pipeline(settings, sender, _ok)
    p._state._user("u")["last_new_content"] = old
    await p.run_once()
    assert sender.titles == ["[OK] 监控服务正常运行"]


async def test_repeated_refresh_failure_alerts_and_degrades(env, monkeypatch):
    settings, sender = env
    settings = Settings(**{**settings.__dict__, "cookie_refresh_enabled": True})
    outcomes = [RefreshResult("keychain_timeout", "x")] * 3 + [None, RefreshResult()]

    async def fake_refresh(settings, dry_run=False):
        return outcomes.pop(0)

    monkeypatch.setattr(pipeline, "refresh_from_chrome", fake_refresh)
    p = _pipeline(settings, sender, _ok)
    statuses = [(await p.run_once()).status for _ in range(5)]
    # Below threshold, then alerting, then a throttled round, then recovered
    assert statuses == ["healthy", "healthy", "degraded", "degraded", "healthy"]
    assert sender.titles == ["[COOKIE] Cookie 自动刷新失败"]


async def test_unexpected_exception_is_failed(env, monkeypatch):
    settings, sender = env
    p = _pipeline(settings, sender, _ok)
    monkeypatch.setattr(p._history, "record_batch", lambda *a: 1 / 0)
    result = await p.run_once()
    assert result.status == "failed"
    assert "ZeroDivisionError" in result.last_error


async def test_dry_run_writes_nothing(env):
    settings, _ = env
    p = _pipeline(settings, None, _timeout)
    for _ in range(4):
        await p.run_once()
    assert not settings.data_dir.exists()


def test_health_file_contract(tmp_path):
    path = tmp_path / "data/health.json"
    health = HealthStore(path)
    next_at = now_beijing() + timedelta(minutes=11)
    main.write_health(health, RoundResult(users=1, attempted=4), next_at)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "healthy"
    assert data["last_healthy_cycle_at"] == data["updated_at"]
    assert data["next_cycle_at"].endswith("+00:00")
    assert data["cycle"]["succeeded"] == 4
    assert data["last_error"] is None
    HealthStore(path)  # readable after a restart


def test_self_check(env, tmp_path):
    settings, _ = env
    config = tmp_path / "config.yaml"
    config.write_text("x", encoding="utf-8")
    config.chmod(0o644)
    settings.data_dir.mkdir()
    (settings.data_dir / "state.json").write_text("{bad", encoding="utf-8")
    problems = find_problems(settings, config)
    assert len(problems) == 2
    config.chmod(0o600)
    (settings.data_dir / "state.json").write_text("{}", encoding="utf-8")
    assert find_problems(settings, config) == []
