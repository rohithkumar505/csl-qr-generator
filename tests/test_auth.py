"""Authentication and session tests using the fake Firebase."""

from conftest import login_user, new_client, post_form, register_user


def test_register_logs_user_in_and_hashes_password(client, fake):
    response = register_user(client, email="ADA@Example.com")
    assert response.status_code == 302

    stored = list(fake.users.values())[0]
    assert stored["email"] == "ada@example.com"  # normalised
    assert stored["password_hash"] != "passw0rd1"
    assert stored["password_hash"].startswith(("scrypt:", "pbkdf2:"))
    assert client.get("/dashboard").status_code == 200


def test_duplicate_email_and_weak_password_rejected(client):
    register_user(client)
    fresh = new_client()
    assert register_user(fresh).status_code == 400

    weak = post_form(
        fresh,
        "/register",
        {"name": "Bob", "email": "bob@example.com", "password": "short",
         "confirm_password": "short"},
        page="/register",
    )
    assert weak.status_code == 400


def test_login_wrong_then_correct_and_logout(client):
    register_user(client)
    post_form(client, "/logout")

    assert client.get("/dashboard").status_code == 302
    assert login_user(client, password="wrongpass1").status_code == 401
    assert login_user(client).status_code == 302
    assert client.get("/dashboard").status_code == 200


def test_login_next_redirect_cannot_leave_site(client):
    register_user(client)
    post_form(client, "/logout")

    response = client.post(
        "/login?next=https://evil.example",
        data={
            "email": "user@example.com",
            "password": "passw0rd1",
            "csrf_token": _token(client),
        },
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/dashboard")


def _token(client):
    from conftest import get_csrf_token

    return get_csrf_token(client, "/login")


def test_settings_password_change_flow(client, fake):
    register_user(client)

    wrong_current = post_form(
        client, "/settings/password",
        {"current_password": "badpass1", "new_password": "newpass123",
         "confirm_password": "newpass123"},
        page="/settings",
    )
    assert wrong_current.status_code == 400

    changed = post_form(
        client, "/settings/password",
        {"current_password": "passw0rd1", "new_password": "newpass123",
         "confirm_password": "newpass123"},
        page="/settings",
    )
    assert changed.status_code == 302

    post_form(client, "/logout")
    assert login_user(client, password="passw0rd1").status_code == 401
    assert login_user(client, password="newpass123").status_code == 302
