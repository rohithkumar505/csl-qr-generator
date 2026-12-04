"""
Input validation helpers.

Keeping validators in one place means every route validates input the
same way. Functions here return cleaned values or raise/return clear
messages that routes can show to the user. Nothing in this module talks
to Firebase or Flask's request object, so it is easy to unit-test
(Phase 8).
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# Deliberately simple, beginner-readable email pattern. It checks the
# overall shape (something @ something . something) without spaces.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_HEX_COLOUR_RE = re.compile(r"^#(?:[0-9a-fA-F]{6})$")

# Only web-safe redirect/QR destinations are allowed. Restricting the
# scheme here is also the open-redirect guard used by dynamic QRs
# (Phase 5): values such as "javascript:..." or "//evil.example" fail.
_ALLOWED_URL_SCHEMES = ("http://", "https://")


def normalize_email(email: str) -> str:
    """Return an email trimmed and lower-cased for storage/lookup."""
    return (email or "").strip().lower()


def validate_name(name: str) -> tuple[str, list[str]]:
    """Validate a display name. Returns ``(clean_name, errors)``."""
    clean = (name or "").strip()
    errors: list[str] = []
    if len(clean) < 2:
        errors.append("Please enter your name (at least 2 characters).")
    elif len(clean) > 80:
        errors.append("Name must be 80 characters or fewer.")
    return clean, errors


def validate_email(email: str) -> tuple[str, list[str]]:
    """Validate an email address. Returns ``(clean_email, errors)``."""
    clean = normalize_email(email)
    errors: list[str] = []
    if not clean:
        errors.append("Please enter your email address.")
    elif len(clean) > 254 or not _EMAIL_RE.match(clean):
        errors.append("Please enter a valid email address.")
    return clean, errors


def validate_password(password: str, confirm_password: str | None = None) -> list[str]:
    """Validate a new password. Returns a list of error messages.

    Rules are intentionally visible and explainable in a viva:
    at least 8 characters, with at least one letter and one number.
    Passwords themselves are never stored - only a hash (app.py uses
    Werkzeug's ``generate_password_hash``).
    """
    errors: list[str] = []
    password = password or ""
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    if not any(char.isalpha() for char in password):
        errors.append("Password must contain at least one letter.")
    if not any(char.isdigit() for char in password):
        errors.append("Password must contain at least one number.")
    if confirm_password is not None and password != confirm_password:
        errors.append("Passwords do not match.")
    return errors


def is_safe_url(url: str) -> bool:
    """True only for absolute http/https URLs with a host.

    Used for QR website content now and for dynamic-QR destinations in
    Phase 5, where it prevents open-redirect abuse.
    """
    candidate = (url or "").strip()
    if not candidate or any(char.isspace() for char in candidate):
        return False
    if not candidate.lower().startswith(_ALLOWED_URL_SCHEMES):
        return False
    try:
        parsed = urlparse(candidate)
        # Accessing .port forces urllib to validate a malformed port.
        _ = parsed.port
    except ValueError:
        return False
    return bool(parsed.hostname)


def validate_hex_colour(value: str, field_label: str = "Colour") -> tuple[str, list[str]]:
    """Validate a ``#RRGGBB`` colour. Returns ``(clean_value, errors)``."""
    clean = (value or "").strip()
    if not _HEX_COLOUR_RE.match(clean):
        return clean, [f"{field_label} must be a hex colour such as #111827."]
    return clean.lower(), []
