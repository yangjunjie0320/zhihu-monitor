import time

from src.cookie_refresh import to_unix_expiry, write_netscape
from src.cookies import days_until_expiry, load_cookie_header, login_anchor_expires

FUTURE = int(time.time()) + 90 * 86400
SOON = int(time.time()) + 2 * 86400


def _cookie(name, value, expires=FUTURE, domain=".zhihu.com", http_only=False):
    return {
        "domain": domain,
        "path": "/",
        "secure": True,
        "expires": expires,
        "name": name,
        "value": value,
        "httpOnly": http_only,
    }


def test_write_netscape_roundtrip(tmp_path):
    target = tmp_path / "cookies.txt"
    write_netscape([_cookie("z_c0", "tok", http_only=True), _cookie("d_c0", "dev")], target)
    header = load_cookie_header(target)
    assert "z_c0=tok" in header  # HttpOnly prefix must not hide the cookie
    assert "d_c0=dev" in header
    assert login_anchor_expires(target) == FUTURE


def test_write_netscape_is_atomic_and_leaves_no_tmp(tmp_path):
    target = tmp_path / "cookies.txt"
    target.write_text("old content", encoding="utf-8")
    write_netscape([_cookie("z_c0", "new")], target)
    assert "z_c0\tnew" in target.read_text(encoding="utf-8")
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".cookies-")]
    assert leftovers == []


def test_write_netscape_skips_nameless_cookies(tmp_path):
    target = tmp_path / "cookies.txt"
    write_netscape([_cookie("", "x"), _cookie("z_c0", "tok")], target)
    lines = [
        line for line in target.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") or line.startswith("#HttpOnly_")
    ]
    assert len(lines) == 1


def test_days_until_expiry_uses_z_c0(tmp_path):
    target = tmp_path / "cookies.txt"
    write_netscape([_cookie("z_c0", "tok", expires=SOON)], target)
    days = days_until_expiry(target, threshold_days=7)
    assert days is not None and 0 <= days <= 2


def test_days_until_expiry_far_future_is_none(tmp_path):
    target = tmp_path / "cookies.txt"
    write_netscape([_cookie("z_c0", "tok", expires=FUTURE)], target)
    assert days_until_expiry(target, threshold_days=7) is None


def test_days_until_expiry_missing_anchor_is_zero(tmp_path):
    target = tmp_path / "cookies.txt"
    write_netscape([_cookie("d_c0", "dev")], target)
    assert days_until_expiry(target, threshold_days=7) == 0
    assert days_until_expiry(tmp_path / "absent.txt", threshold_days=7) == 0


def test_to_unix_expiry_converts_chrome_epoch():
    # z_c0 as read from Chrome on the mac mini, 2027-06-19 23:17:14 +08:00
    assert to_unix_expiry(13457891834295212) == 1813418234
    assert to_unix_expiry(1813418234) == 1813418234
    assert to_unix_expiry(0) == 0
    assert to_unix_expiry(None) == 0
