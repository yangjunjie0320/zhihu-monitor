from datetime import datetime

from src.history import ContentHistory
from src.models import ContentType, Item


def _item(item_id="1", content_hash="h1", title="t"):
    return Item(
        id=item_id,
        content_type=ContentType.ANSWER,
        title=title,
        url=f"https://example.com/{item_id}",
        summary="s",
        created_time=datetime(2026, 7, 1, 12, 0),
        content_hash=content_hash,
    )


def test_first_sight_is_new(tmp_path):
    history = ContentHistory(tmp_path)
    new, updated = history.record_batch("u", [_item()])
    assert [i.id for i in new] == ["1"]
    assert updated == []


def test_unchanged_item_skipped(tmp_path):
    history = ContentHistory(tmp_path)
    history.record_batch("u", [_item()])
    new, updated = history.record_batch("u", [_item()])
    assert new == [] and updated == []


def test_hash_change_is_updated_and_versioned(tmp_path):
    history = ContentHistory(tmp_path)
    history.record_batch("u", [_item(content_hash="h1")])
    new, updated = history.record_batch("u", [_item(content_hash="h2", title="t2")])
    assert new == []
    assert [i.id for i in updated] == ["1"]
    assert history.version_count("u", "1") == 2


def test_diff_batch_is_read_only(tmp_path):
    history = ContentHistory(tmp_path)
    new, updated = history.diff_batch("u", [_item()])
    assert [i.id for i in new] == ["1"]
    # Nothing written: a second diff still reports the item as new
    new2, _ = history.diff_batch("u", [_item()])
    assert [i.id for i in new2] == ["1"]
    assert not (tmp_path / "history").exists() or not any((tmp_path / "history").rglob("*.json"))


def test_duplicate_in_batch_counted_once(tmp_path):
    history = ContentHistory(tmp_path)
    new, updated = history.record_batch("u", [_item(), _item()])
    assert [i.id for i in new] == ["1"]
    assert updated == []
