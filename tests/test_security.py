"""Security hardening tests: CSRF, headers, Setup Mode, error pages."""

from conftest import get_csrf_token, post_form, register_user


def test_security_headers_present(client):
    response = client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_csrf_token_required_for_state_changing_posts(client):
    # No token at all -> rejected before any account is created.
    response = client.post(
        "/register",
        data={"name": "Test", "email": "a@b.com", "password": "passw0rd1",
              "confirm_password": "passw0rd1"},
    )
    assert response.status_code == 400

    # Wrong token -> rejected.
    response = client.post(
        "/register",
        data={"name": "Test", "email": "a@b.com", "password": "passw0rd1",
              "confirm_password": "passw0rd1", "csrf_token": "forged"},
    )
    assert response.status_code == 400

    # Real token from the rendered form -> works.
    assert register_user(client).status_code == 302


def test_csrf_required_for_delete(client, fake):
    register_user(client)
    token = get_csrf_token(client, "/generate")
    saved = client.post(
        "/api/qr/save",
        data={"title": "Site", "qr_type": "url", "url": "example.com",
              "foreground": "#111827", "background": "#ffffff", "size": "512",
              "csrf_token": token},
    )
    qr_id = saved.get_json()["id"]

    assert client.post(f"/qr/{qr_id}/delete").status_code == 400
    assert qr_id in fake.qr_codes
    assert post_form(client, f"/qr/{qr_id}/delete").status_code == 302


def test_friendly_404_page(client):
    response = client.get("/this-page-does-not-exist")
    assert response.status_code == 404
    assert b"Page not found" in response.data


def test_health_endpoint_reports_ok(client):
    payload = client.get("/health").get_json()
    assert payload["app"] == "ok"
    assert payload["firebase"]["configured"] is True  # fake is installed


def test_setup_mode_without_firebase(monkeypatch):
    """Without the fake (no credentials), the app stays honest."""
    import firebase_service
    from app import app as real_app

    monkeypatch.setattr(firebase_service, "is_firebase_configured", lambda: False)
    monkeypatch.setattr(
        firebase_service,
        "get_firebase_status",
        lambda deep=False: {
            "configured": False, "mode": "setup", "status": "not_configured",
            "missing_settings": ["FIREBASE_CREDENTIALS_JSON"], "project_id": None,
            "storage_bucket_configured": False, "initialized": False,
            "connection_tested": False, "connection_ok": None,
        },
    )
    setup_client = real_app.test_client()
    assert setup_client.get("/health").get_json()["mode"] == "setup"
    assert setup_client.get("/r/somecode").status_code == 503
    register = post_form(
        setup_client, "/register",
        {"name": "Test", "email": "a@b.com", "password": "passw0rd1",
         "confirm_password": "passw0rd1"},
        page="/register",
    )
    assert register.status_code == 503  # never silently stored elsewhere
