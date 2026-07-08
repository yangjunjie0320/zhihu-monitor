from pathlib import Path

import pytest

from src.config import load_settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads():
    settings = load_settings(REPO_ROOT / "config.example.yaml")
    assert settings.app_id.startswith("cli_")
    assert settings.targets[0].user_id == "shui-qian-xiao-xi"
    assert settings.targets[0].display_name == "马前卒"
    assert settings.targets[0].chat_ids == ("oc_YOUR_CHAT_ID",)
    assert settings.interval_minutes == 11
    assert settings.cookie_refresh_enabled
    assert settings.cookie_file.is_absolute()


def test_unknown_key_rejected(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n  - user_id: a\n    chat_ids: [c1]\nintreval_minutes: 5\n",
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
        "targets:\n  - user_id: a\n    chat_ids: [c1]\ndata_dir: mydata\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.data_dir == tmp_path / "mydata"


def test_unique_chat_ids(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n"
        "  - {user_id: a, chat_ids: [c1, c2]}\n"
        "  - {user_id: b, chat_ids: [c1]}\n",
        encoding="utf-8",
    )
    assert load_settings(config).unique_chat_ids == ["c1", "c2"]


def test_empty_chat_ids_allowed_at_load(tmp_path):
    # --list-chats must be runnable before chat_ids are known
    config = tmp_path / "config.yaml"
    config.write_text("targets:\n  - user_id: a\n", encoding="utf-8")
    settings = load_settings(config)
    assert settings.targets[0].chat_ids == ()


def test_duplicate_user_id_rejected(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "targets:\n"
        "  - {user_id: a, chat_ids: [c1]}\n"
        "  - {user_id: a, chat_ids: [c2]}\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="duplicate user_id"):
        load_settings(config)
