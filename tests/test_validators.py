"""Unit tests for validators.py (no Flask or Firebase needed)."""

import validators


def test_normalize_email_trims_and_lowercases():
    assert validators.normalize_email("  ADA@Example.COM ") == "ada@example.com"


def test_validate_email_accepts_and_rejects():
    assert validators.validate_email("person@example.com")[1] == []
    assert validators.validate_email("not-an-email")[1]
    assert validators.validate_email("")[1]


def test_validate_password_rules():
    assert validators.validate_password("passw0rd", "passw0rd") == []
    assert validators.validate_password("short", "short")
    assert validators.validate_password("onlyletters", "onlyletters")
    assert validators.validate_password("12345678", "12345678")
    assert validators.validate_password("passw0rd", "different1")


def test_is_safe_url_allows_only_http_https_with_host():
    assert validators.is_safe_url("https://example.com/page?q=1")
    assert validators.is_safe_url("http://example.com")
    for bad in (
        "javascript:alert(1)",
        "data:text/html;base64,AAAA",
        "ftp://example.com",
        "//evil.example/path",
        "https://",
        "https://exa mple.com",
        "",
    ):
        assert not validators.is_safe_url(bad), bad


def test_validate_hex_colour():
    assert validators.validate_hex_colour("#A1b2C3") == ("#a1b2c3", [])
    assert validators.validate_hex_colour("red")[1]
    assert validators.validate_hex_colour("#12345")[1]
