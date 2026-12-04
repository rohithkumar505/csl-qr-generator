"""Unit tests for qr_service payload builders and PNG rendering."""

import io

import pytest
from PIL import Image

import qr_service


def test_url_payload_adds_https_and_rejects_schemes():
    assert qr_service.build_payload("url", {"url": "example.com"}) == "https://example.com"
    for bad in ("javascript:alert(1)", "data:text/html,hi", "ftp://example.com"):
        with pytest.raises(qr_service.QRValidationError):
            qr_service.build_payload("url", {"url": bad})


def test_text_email_phone_payloads():
    assert qr_service.build_payload("text", {"text": " Hello "}) == "Hello"
    assert (
        qr_service.build_payload("email", {"email": "a@b.com", "subject": "Hi there"})
        == "mailto:a@b.com?subject=Hi%20there"
    )
    assert qr_service.build_payload("phone", {"phone": "+91 98765-43210"}) == "tel:+919876543210"
    with pytest.raises(qr_service.QRValidationError):
        qr_service.build_payload("phone", {"phone": "12"})


def test_wifi_payload_escaping_and_open_network():
    payload = qr_service.build_payload(
        "wifi",
        {"wifi_ssid": "Home;WiFi", "wifi_password": "p@ss:word", "wifi_encryption": "WPA"},
    )
    assert payload == r"WIFI:T:WPA;S:Home\;WiFi;P:p@ss\:word;;"
    assert (
        qr_service.build_payload("wifi", {"wifi_ssid": "Cafe", "wifi_encryption": "nopass"})
        == "WIFI:T:NOPASS;S:Cafe;;"
    )
    with pytest.raises(qr_service.QRValidationError):
        qr_service.build_payload("wifi", {"wifi_ssid": "X", "wifi_encryption": "WPA"})


def test_vcard_payload_contains_contact_fields():
    payload = qr_service.build_payload(
        "vcard",
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "contact_phone": "+91 98765 43210",
            "contact_email": "ada@example.com",
            "organisation": "CSE Dept",
        },
    )
    assert "BEGIN:VCARD" in payload and "END:VCARD" in payload
    assert "FN:Ada Lovelace" in payload
    assert "TEL;TYPE=CELL:+919876543210" in payload
    assert "EMAIL:ada@example.com" in payload


def test_generate_png_exact_size_and_colours_validation():
    png = qr_service.generate_qr_png("https://example.com", size=256)
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    assert image.size == (256, 256)

    with pytest.raises(qr_service.QRValidationError):
        qr_service.generate_qr_png("x", foreground="#ffffff", background="#ffffff")
    with pytest.raises(qr_service.QRValidationError):
        qr_service.generate_qr_png("x", size=300)


def test_generate_png_with_logo_and_bad_logo():
    buffer = io.BytesIO()
    Image.new("RGBA", (80, 80), (37, 99, 235, 255)).save(buffer, format="PNG")

    png = qr_service.generate_qr_png("https://example.com", size=512, logo_bytes=buffer.getvalue())
    assert Image.open(io.BytesIO(png)).size == (512, 512)

    with pytest.raises(qr_service.QRValidationError):
        qr_service.generate_qr_png("https://example.com", logo_bytes=b"not-an-image")
