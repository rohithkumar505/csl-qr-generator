"""Saved-QR cloud storage, history and ownership-isolation tests."""

from conftest import new_client, post_form, register_user


def _save_qr(client, **overrides):
    data = {
        "title": "College Site",
        "qr_type": "url",
        "url": "example.com",
        "foreground": "#111827",
        "background": "#ffffff",
        "size": "512",
    }
    data.update(overrides)
    # /api/qr/save reads the token from the submitted form (generate page).
    from conftest import get_csrf_token

    data["csrf_token"] = get_csrf_token(client, "/generate")
    return client.post("/api/qr/save", data=data)


def _register_second_user(client):
    other = new_client()
    register_user(other, name="Other User", email="other@example.com")
    return other


def test_save_uploads_png_and_writes_metadata(client, fake):
    register_user(client)
    response = _save_qr(client)
    assert response.status_code == 201

    qr_id = response.get_json()["id"]
    document = fake.qr_codes[qr_id]
    owner_id = document["user_id"]
    assert document["storage_path"] == f"qr_codes/{owner_id}/{qr_id}.png"
    assert document["storage_path"] in fake.blobs
    assert fake.blobs[document["storage_path"]].startswith(b"\x89PNG")
    assert document["is_dynamic"] is False


def test_anonymous_cannot_save_or_view_history(client):
    fresh = new_client()
    assert fresh.get("/history").status_code == 302
    assert _save_qr(fresh).status_code in (302, 400)  # login redirect / CSRF-safe


def test_history_search_and_filters(client, fake):
    register_user(client)
    _save_qr(client)
    _save_qr(client, title="Home WiFi", qr_type="wifi", url="",
             wifi_ssid="HomeNet", wifi_password="secret123", wifi_encryption="WPA")

    history = client.get("/history")
    assert history.status_code == 200
    assert b"College Site" in history.data
    assert b"Wi-Fi network: HomeNet" in history.data
    assert b"secret123" not in history.data  # Wi-Fi password never rendered

    assert b"College Site" in client.get("/history?q=college").data
    assert b"College Site" not in client.get("/history?q=zzz").data
    assert b"College Site" in client.get("/history?type=url").data
    assert b"College Site" not in client.get("/history?type=wifi").data


def test_other_user_cannot_view_download_or_delete(client, fake):
    register_user(client)
    qr_id = _save_qr(client).get_json()["id"]
    other = _register_second_user(client)

    assert other.get(f"/qr/{qr_id}/image").status_code == 404
    assert other.get(f"/qr/{qr_id}/download").status_code == 404
    assert post_form(other, f"/qr/{qr_id}/delete").status_code == 404
    assert qr_id in fake.qr_codes  # untouched

    assert client.get(f"/qr/{qr_id}/image").status_code == 200
    assert client.get(f"/qr/{qr_id}/download").status_code == 200


def test_delete_removes_firestore_doc_and_storage_blob(client, fake):
    register_user(client)
    qr_id = _save_qr(client).get_json()["id"]
    storage_path = fake.qr_codes[qr_id]["storage_path"]

    assert post_form(client, f"/qr/{qr_id}/delete").status_code == 302
    assert qr_id not in fake.qr_codes
    assert storage_path not in fake.blobs
