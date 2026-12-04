"""
Shared pytest fixtures: an in-memory fake of Firebase.

The fake replaces every firebase_service function the app uses, so
the full HTTP behaviour (auth, ownership, dynamic redirects,
analytics) can be tested without real Firebase credentials. This is
a test double only - the real application never stores data locally.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Make ``import app`` work when pytest is run from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import firebase_service  # noqa: E402
from app import app as flask_app  # noqa: E402


class FakeFirebase:
    """Minimal in-memory stand-in for Firestore + Storage."""

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.qr_codes: dict[str, dict] = {}
        self.dynamic_links: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.scans: dict[str, list[dict]] = {}
        self.auth_users: dict[str, str] = {}
        self.activity: list[dict] = []
        self._user_counter = 0

    def _store(self, collection):
        return {
            "users": self.users,
            "qr_codes": self.qr_codes,
            "dynamic_links": self.dynamic_links,
        }[collection]

    # Firestore-style helpers -------------------------------------------------
    def add_document(self, collection, data, document_id=None):
        if document_id is None:
            self._user_counter += 1
            document_id = f"user{self._user_counter}"
        document = dict(data)
        document["id"] = document_id
        self._store(collection)[document_id] = document
        return document_id

    def get_document(self, collection, document_id):
        document = self._store(collection).get(document_id)
        return dict(document) if document else None

    def update_document(self, collection, document_id, data):
        self._store(collection)[document_id].update(data)

    def delete_document(self, collection, document_id):
        self._store(collection).pop(document_id, None)

    def query_documents(self, collection, filters=None, order_by=None,
                        descending=False, limit=None):
        rows = list(self._store(collection).values())
        for field, _operator, value in filters or []:
            rows = [row for row in rows if row.get(field) == value]
        if limit:
            rows = rows[:limit]
        return [dict(row) for row in rows]

    def server_timestamp(self):
        return datetime.now(timezone.utc)

    # Storage-style helpers --------------------------------------------------
    def upload_png(self, storage_path, png_bytes):
        self.blobs[storage_path] = png_bytes
        return storage_path

    def download_bytes(self, storage_path):
        return self.blobs[storage_path]

    def delete_file(self, storage_path):
        return self.blobs.pop(storage_path, None) is not None

    # Dynamic scan helpers ---------------------------------------------------
    def add_subcollection_document(self, collection, document_id, subcollection, data):
        self.scans.setdefault(document_id, []).append(dict(data))
        return "scan-id"

    def increment_field(self, collection, document_id, field, amount=1):
        document = self._store(collection)[document_id]
        document[field] = document.get(field, 0) + amount

    def list_subcollection_documents(self, collection, document_id, subcollection,
                                     order_by=None, descending=True, limit=None):
        rows = [dict(row, id=str(index)) for index, row in enumerate(self.scans.get(document_id, []))]
        return rows[:limit] if limit else rows

    def delete_subcollection_documents(self, collection, document_id, subcollection, limit=500):
        return len(self.scans.pop(document_id, []))

    # Firebase Authentication mirror + activity log ----------------------
    def ensure_auth_user(self, email, password=None, display_name=None):
        return self.auth_users.setdefault(email, f"auth-{email}")

    def record_email_sign_in(self, email, password):
        return self.auth_users.get(email)

    def auth_update_password(self, auth_uid, new_password):
        return True

    def sign_in_with_google_id_token(self, id_token):
        return None

    def log_activity(self, user_id, action, detail=""):
        self.activity.append(
            {"user_id": user_id, "action": action, "detail": detail,
             "created_at": datetime.now(timezone.utc)}
        )

    def get_recent_activity(self, user_id, limit=8):
        rows = [row for row in self.activity if row["user_id"] == user_id]
        return rows[-limit:][::-1]


@pytest.fixture()
def fake(monkeypatch):
    """Patch firebase_service with the fake and return it."""
    fake_firebase = FakeFirebase()

    monkeypatch.setattr(firebase_service, "is_firebase_configured", lambda: True)
    monkeypatch.setattr(
        firebase_service,
        "get_firebase_status",
        lambda deep=False: {
            "configured": True,
            "mode": "cloud",
            "status": "ready",
            "missing_settings": [],
            "project_id": "fake-project",
            "storage_bucket_configured": True,
            "initialized": True,
            "connection_tested": False,
            "connection_ok": None,
        },
    )
    for name in (
        "add_document", "get_document", "update_document", "delete_document",
        "query_documents", "server_timestamp", "upload_png", "download_bytes",
        "delete_file", "add_subcollection_document", "increment_field",
        "list_subcollection_documents", "delete_subcollection_documents",
        "ensure_auth_user", "record_email_sign_in", "auth_update_password",
        "sign_in_with_google_id_token", "log_activity", "get_recent_activity",
    ):
        monkeypatch.setattr(firebase_service, name, getattr(fake_firebase, name))

    return fake_firebase


@pytest.fixture()
def client(fake):
    flask_app.config.update(TESTING=True)
    # Do not use ``with flask_app.test_client()`` here: the context
    # manager preserves request context and makes later test clients
    # share the first client's session cookie, breaking second-user
    # isolation tests.
    yield flask_app.test_client()


def new_client():
    """Return an independent test client with its own cookie jar.

    Note: Flask test clients can share the first client's session
    cookie, so second-user tests use this and explicitly clear it.
    """
    independent = flask_app.test_client()
    independent.delete_cookie("session")
    return independent


_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def get_csrf_token(client, page="/generate"):
    """Read the CSRF token from a rendered form page."""
    response = client.get(page)
    match = _CSRF_RE.search(response.get_data(as_text=True))
    assert match, (
        f"No CSRF token found on {page} "
        f"(status {response.status_code}, location {response.headers.get('Location')})"
    )
    return match.group(1)


def post_form(client, url, data=None, page="/generate"):
    """POST a form with a valid CSRF token, like a real browser."""
    payload = dict(data or {})
    payload["csrf_token"] = get_csrf_token(client, page)
    return client.post(url, data=payload)


def register_user(client, name="Test User", email="user@example.com", password="passw0rd1"):
    return post_form(
        client,
        "/register",
        {
            "name": name,
            "email": email,
            "password": password,
            "confirm_password": password,
        },
        page="/register",
    )


def login_user(client, email="user@example.com", password="passw0rd1"):
    return post_form(
        client,
        "/login",
        {"email": email, "password": password},
        page="/login",
    )
