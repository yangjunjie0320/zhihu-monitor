from pathlib import Path

import pytest

from src.config import load_settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads():
    settings = load_settings(REPO_ROOT / "config.example.yaml")
    assert settings.targets[0].user_id == "shui-qian-xiao-xi"
    assert settings.targets[0].display_name == "马前卒"
    assert settings.interval_minutes == 11
    assert settings.cookie_file.is_absolute()


def test_unknown_key_rejected(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n  - user_id: a\n    webhook_url: http://x\nintreval_minutes: 5\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="unknown config keys"):
        load_settings(config)


def test_missing_targets_rejected(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("interval_minutes: 5\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no targets"):
        load_settings(config)


def test_relative_paths_resolve_against_config_dir(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n  - user_id: a\n    webhook_url: http://x\ndata_dir: mydata\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.data_dir == tmp_path / "mydata"


def test_duplicate_webhooks_deduplicated(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n"
        "  - {user_id: a, webhook_url: http://x}\n"
        "  - {user_id: b, webhook_url: http://x}\n"
        "  - {user_id: a, webhook_url: http://y}\n",
        encoding="utf-8",
    )
    assert load_settings(config).unique_webhooks == ["http://x", "http://y"]
