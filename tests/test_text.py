from src.text import extract_summary, strip_html


def test_strip_html_tags_and_entities():
    assert strip_html("<p>a&amp;b</p> <b>c</b>") == "a&b c"


def test_strip_html_collapses_whitespace():
    assert strip_html("a\n\n  b\tc") == "a b c"


def test_extract_summary_short_text_unchanged():
    assert extract_summary("hello") == "hello"


def test_extract_summary_truncates_with_ellipsis():
    text = "x" * 250
    result = extract_summary(text)
    assert len(result) == 203
    assert result.endswith("...")
