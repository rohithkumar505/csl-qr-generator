"""
QR code generation service.

This module converts user-friendly form values into the exact text
payload that a phone camera expects, then renders that payload as a
customised PNG with the ``qrcode`` and ``Pillow`` libraries.

It deliberately knows nothing about Flask, sessions or Firebase:
routes pass plain dictionaries in and receive PNG bytes out, which
keeps the QR logic easy to understand and unit-test (Phase 8).
"""

from __future__ import annotations

import io
import re
from typing import Optional
from urllib.parse import quote

import qrcode
from PIL import Image
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_M

import validators

QR_TYPES = ("url", "text", "email", "phone", "wifi", "vcard")
ALLOWED_SIZES = (256, 512, 1024)
MAX_PAYLOAD_LENGTH = 2000
MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB

_PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")


class QRValidationError(ValueError):
    """Raised when QR input is invalid; message is safe to show users."""


# ---------------------------------------------------------------------------
# Payload builders - one function per QR type
# ---------------------------------------------------------------------------

def _clean(value: object) -> str:
    return str(value or "").strip()


def build_url_payload(fields: dict) -> str:
    """Website URL. Adds https:// when the user omitted the scheme."""
    url = _clean(fields.get("url"))
    if not url:
        raise QRValidationError("Please enter a website URL.")
    # Reject explicit non-web schemes such as javascript:, data: or
    # ftp:. A bare "example.com" is fine and gets https:// added below.
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url) and not url.lower().startswith(
        ("http://", "https://")
    ):
        raise QRValidationError(
            "Please enter a valid website URL beginning with http:// or https://."
        )
    if "://" not in url:
        url = "https://" + url
    if not validators.is_safe_url(url):
        raise QRValidationError(
            "Please enter a valid website URL beginning with http:// or https://."
        )
    return url


def build_text_payload(fields: dict) -> str:
    text = _clean(fields.get("text"))
    if not text:
        raise QRValidationError("Please enter some text.")
    return text


def build_email_payload(fields: dict) -> str:
    """Email payload in the standard ``mailto:`` format."""
    email, errors = validators.validate_email(_clean(fields.get("email")))
    if errors:
        raise QRValidationError(errors[0])

    params = []
    subject = _clean(fields.get("subject"))
    body = _clean(fields.get("body"))
    if subject:
        params.append("subject=" + quote(subject))
    if body:
        params.append("body=" + quote(body))

    payload = f"mailto:{email}"
    if params:
        payload += "?" + "&".join(params)
    return payload


def build_phone_payload(fields: dict) -> str:
    """Phone payload in the standard ``tel:`` format."""
    raw = _clean(fields.get("phone"))
    # Phones are commonly typed as "+91 98765-43210" - keep digits and +.
    normalised = re.sub(r"[\s\-()]", "", raw)
    if not _PHONE_RE.match(normalised):
        raise QRValidationError(
            "Please enter a valid phone number (7-15 digits, optional leading +)."
        )
    return f"tel:{normalised}"


def _escape_wifi(value: str) -> str:
    """Escape characters that have special meaning in a WIFI payload."""
    return re.sub(r"([\\;,:\"])", r"\\\1", value)


def build_wifi_payload(fields: dict) -> str:
    """Wi-Fi payload understood by Android and iOS cameras.

    Format: ``WIFI:T:WPA;S:<ssid>;P:<password>;;``
    ``T:nopass`` is used for open networks and omits the password.
    """
    ssid = _clean(fields.get("wifi_ssid"))
    password = _clean(fields.get("wifi_password"))
    encryption = _clean(fields.get("wifi_encryption") or "WPA").upper()
    hidden = _clean(fields.get("wifi_hidden")).lower() in {"1", "true", "on", "yes"}

    if not ssid:
        raise QRValidationError("Please enter the Wi-Fi network name (SSID).")
    if encryption not in {"WPA", "WEP", "NOPASS"}:
        raise QRValidationError("Wi-Fi security type must be WPA, WEP or open (nopass).")
    if encryption != "NOPASS" and not password:
        raise QRValidationError("Please enter the Wi-Fi password, or choose the open network option.")

    parts = [f"WIFI:T:{encryption}", f"S:{_escape_wifi(ssid)}"]
    if encryption != "NOPASS":
        parts.append(f"P:{_escape_wifi(password)}")
    if hidden:
        parts.append("H:true")
    return ";".join(parts) + ";;"


def _escape_vcard(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def build_vcard_payload(fields: dict) -> str:
    """Contact payload in vCard 3.0 format.

    At minimum a name plus at least one of phone/email is required,
    otherwise the generated contact card would be useless.
    """
    first_name = _clean(fields.get("first_name"))
    last_name = _clean(fields.get("last_name"))
    # The web form names these contact_phone/contact_email so they do
    # not clash with the standalone Phone/Email QR fields.
    phone = _clean(fields.get("contact_phone") or fields.get("phone"))
    email = _clean(fields.get("contact_email") or fields.get("email"))

    if not (first_name or last_name):
        raise QRValidationError("Please enter at least the contact's first or last name.")
    if not phone and not email:
        raise QRValidationError("Please add at least a phone number or an email for the contact.")
    if email:
        _, errors = validators.validate_email(email)
        if errors:
            raise QRValidationError(errors[0])
    if phone:
        # Reuse the phone normalisation/validation, then keep the number.
        phone = build_phone_payload({"phone": phone})[len("tel:"):]

    full_name = f"{first_name} {last_name}".strip()
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"N:{_escape_vcard(last_name)};{_escape_vcard(first_name)};;;",
        f"FN:{_escape_vcard(full_name)}",
    ]

    organisation = _clean(fields.get("organisation"))
    job_title = _clean(fields.get("job_title"))
    website = _clean(fields.get("website"))
    address = _clean(fields.get("address"))

    if organisation:
        lines.append(f"ORG:{_escape_vcard(organisation)}")
    if job_title:
        lines.append(f"TITLE:{_escape_vcard(job_title)}")
    if phone:
        lines.append(f"TEL;TYPE=CELL:{_escape_vcard(phone)}")
    if email:
        lines.append(f"EMAIL:{_escape_vcard(email)}")
    if website:
        website_payload = build_url_payload({"url": website})
        lines.append(f"URL:{_escape_vcard(website_payload)}")
    if address:
        lines.append(f"ADR:;;{_escape_vcard(address)};;;;")

    lines.append("END:VCARD")
    return "\r\n".join(lines)


_BUILDERS = {
    "url": build_url_payload,
    "text": build_text_payload,
    "email": build_email_payload,
    "phone": build_phone_payload,
    "wifi": build_wifi_payload,
    "vcard": build_vcard_payload,
}


def build_payload(qr_type: str, fields: dict) -> str:
    """Build the scannable payload for one of the six QR types."""
    builder = _BUILDERS.get((qr_type or "").lower())
    if builder is None:
        raise QRValidationError(
            "Please choose a QR type: URL, Text, Email, Phone, Wi-Fi or Contact."
        )
    payload = builder(fields or {})
    if len(payload) > MAX_PAYLOAD_LENGTH:
        raise QRValidationError(
            f"That content is too long for one QR code (maximum {MAX_PAYLOAD_LENGTH} characters)."
        )
    return payload


# ---------------------------------------------------------------------------
# PNG rendering and customisation
# ---------------------------------------------------------------------------

def validate_size(size: object) -> int:
    """Return a supported PNG size in pixels (256, 512 or 1024)."""
    try:
        clean = int(size)
    except (TypeError, ValueError) as exc:
        raise QRValidationError("QR size must be 256, 512 or 1024 pixels.") from exc
    if clean not in ALLOWED_SIZES:
        raise QRValidationError("QR size must be 256, 512 or 1024 pixels.")
    return clean


def validate_colours(foreground: str, background: str) -> tuple[str, str]:
    fg, fg_errors = validators.validate_hex_colour(foreground, "Foreground colour")
    bg, bg_errors = validators.validate_hex_colour(background, "Background colour")
    errors = fg_errors + bg_errors
    if errors:
        raise QRValidationError(errors[0])
    if fg == bg:
        raise QRValidationError("Foreground and background colours cannot be the same.")
    return fg, bg


def _validated_logo_image(logo_bytes: bytes) -> Image.Image:
    if not logo_bytes:
        raise QRValidationError("The uploaded logo file is empty.")
    if len(logo_bytes) > MAX_LOGO_BYTES:
        raise QRValidationError("Logo must be 2 MB or smaller.")
    try:
        logo = Image.open(io.BytesIO(logo_bytes))
        logo.verify()  # detects truncated/corrupt image files
        logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
    except Exception as exc:
        raise QRValidationError("Logo must be a valid PNG, JPG or WebP image.") from exc
    return logo


def _paste_centre_logo(qr_image: Image.Image, logo_bytes: bytes) -> Image.Image:
    """Paste a logo in the centre with a clean white backing pad.

    The logo covers at most about 22% of the QR width. Combined with
    high error correction (used by ``generate_qr_png`` when a logo is
    present), phones can still scan the code reliably.
    """
    logo = _validated_logo_image(logo_bytes)
    qr_image = qr_image.convert("RGBA")

    max_logo_size = int(qr_image.width * 0.22)
    logo.thumbnail((max_logo_size, max_logo_size), Image.LANCZOS)

    padding = max(6, int(qr_image.width * 0.015))
    backing = Image.new(
        "RGBA",
        (logo.width + padding * 2, logo.height + padding * 2),
        (255, 255, 255, 255),
    )
    backing.paste(logo, (padding, padding), logo)

    position = (
        (qr_image.width - backing.width) // 2,
        (qr_image.height - backing.height) // 2,
    )
    qr_image.paste(backing, position, backing)
    return qr_image


def generate_qr_png(
    payload: str,
    foreground: str = "#111827",
    background: str = "#ffffff",
    size: int = 512,
    logo_bytes: Optional[bytes] = None,
) -> bytes:
    """Render ``payload`` as PNG bytes at exactly ``size`` x ``size``.

    A logo uses ERROR_CORRECT_H (the strongest level, about 30% of the
    code can be covered/damaged) - that is what makes centre logos safe.
    """
    if not payload or not str(payload).strip():
        raise QRValidationError("There is no content to put into the QR code.")
    if len(payload) > MAX_PAYLOAD_LENGTH:
        raise QRValidationError("That content is too long for one QR code.")

    fg, bg = validate_colours(foreground, background)
    size = validate_size(size)

    qr = qrcode.QRCode(
        error_correction=ERROR_CORRECT_H if logo_bytes else ERROR_CORRECT_M,
        border=4,  # the standard quiet zone scanners expect
        box_size=10,
    )
    qr.add_data(payload)
    qr.make(fit=True)

    image = qr.make_image(fill_color=fg, back_color=bg).convert("RGBA")
    # Rendered size depends on how much data the QR holds; normalise it
    # to the exact requested pixel size with nearest-neighbour scaling
    # so the square modules stay sharp.
    image = image.resize((size, size), Image.NEAREST)

    if logo_bytes:
        image = _paste_centre_logo(image, logo_bytes)

    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


def generate_qr_from_fields(
    qr_type: str,
    fields: dict,
    foreground: str = "#111827",
    background: str = "#ffffff",
    size: int = 512,
    logo_bytes: Optional[bytes] = None,
) -> tuple[str, bytes]:
    """Build a payload and render it. Returns ``(payload, png_bytes)``."""
    payload = build_payload(qr_type, fields)
    png_bytes = generate_qr_png(payload, foreground, background, size, logo_bytes)
    return payload, png_bytes
