"""
Firebase integration layer (Firestore database + Firestore image data).

QR PNGs are stored as byte fields inside Firestore documents (collection
``qr_image_data``). This keeps the whole app on the free Spark plan: since
2025 a separate Firebase Storage bucket requires the paid Blaze plan,
while a generated QR PNG is only a few KB — far below Firestore's 1 MB
per-document limit. Metadata and images therefore live in the same
cloud database (DBaaS), still served only through ownership-checked
Flask routes, never through public URLs.

All Firebase access in the project goes through this module. Routes in
``app.py`` never import the Firebase Admin SDK directly, which keeps the
cloud code in one beginner-readable place and makes the rest of the app
easy to test.

Configuration comes exclusively from environment variables via
``config.py``. No credentials exist in frontend code. If Firebase is not
configured, functions raise :class:`FirebaseNotConfigured` and the app
shows Setup Mode instead of faking persistence.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional

import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials, firestore

from config import (
    Config,
    get_missing_firebase_settings,
    is_google_auth_configured,
    load_credentials_dict,
)


class FirebaseNotConfigured(RuntimeError):
    """Raised when a cloud feature is used before Firebase is set up."""


class FirebaseConfigurationError(RuntimeError):
    """Raised when Firebase settings exist but cannot initialise."""


_firebase_app: Optional[firebase_admin.App] = None
_firestore_client = None


def is_firebase_configured() -> bool:
    """Return True when required Firebase settings are present/valid."""
    return not get_missing_firebase_settings()


def get_firebase_status(deep: bool = False) -> dict[str, Any]:
    """Return safe Firebase status information for ``/health`` and the UI.

    The returned dictionary never contains the private key, client email
    credentials material, or the raw credentials JSON. By default this is
    a configuration check only. With ``deep=True`` it also attempts a
    real Firestore read, so a response can distinguish "configured" from
    "actually reachable".
    """
    missing = get_missing_firebase_settings()

    try:
        credentials_data = load_credentials_dict()
        configuration_error = None
    except ValueError as exc:
        credentials_data = {}
        configuration_error = str(exc)

    configured = not missing and configuration_error is None
    status = {
        "configured": configured,
        "status": "ready" if configured else "not_configured",
        "mode": "cloud" if configured else "setup",
        "missing_settings": missing,
        "project_id": credentials_data.get("project_id") if configured else None,
        "image_storage": "firestore",
        "auth_api_configured": bool(Config.FIREBASE_API_KEY),
        "google_sign_in_configured": is_google_auth_configured(),
        "storage_bucket_configured": bool(Config.FIREBASE_STORAGE_BUCKET),
        "initialized": _firebase_app is not None,
        "connection_tested": False,
        "connection_ok": None,
    }

    if configuration_error:
        status["status"] = "invalid_configuration"
        status["error"] = configuration_error
        return status

    if deep and configured:
        status["connection_tested"] = True
        try:
            # Reading a document that normally does not exist is enough
            # to verify credentials, project access and network access.
            get_db().collection("_health").document("connectivity").get()
            status["connection_ok"] = True
            status["status"] = "connected"
            status["initialized"] = True
        except Exception as exc:  # Firebase SDK raises several error types.
            status["connection_ok"] = False
            status["status"] = "connection_failed"
            # Exception messages from the SDK do not contain our private
            # key. Keep the message short and useful for setup/debugging.
            status["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"

    return status


def initialize_firebase():
    """Initialise the Firebase Admin SDK once (lazy initialisation).

    Lazy means importing this module and starting Flask never require
    Firebase. Initialisation happens only when a cloud feature or a deep
    health check is actually used.
    """
    global _firebase_app

    if _firebase_app is not None:
        return _firebase_app
    if firebase_admin._apps:
        _firebase_app = firebase_admin.get_app()
        return _firebase_app

    missing = get_missing_firebase_settings()
    if missing:
        raise FirebaseNotConfigured(
            "Firebase is not configured. Missing: " + ", ".join(missing)
        )

    try:
        credentials_data = load_credentials_dict()
        certificate = credentials.Certificate(credentials_data)
        # A Storage bucket is optional now (images live in Firestore);
        # only pass it when one is actually configured.
        options = {}
        if Config.FIREBASE_STORAGE_BUCKET:
            options["storageBucket"] = Config.FIREBASE_STORAGE_BUCKET
        _firebase_app = firebase_admin.initialize_app(certificate, options)
    except Exception as exc:
        raise FirebaseConfigurationError(
            f"Firebase could not be initialised ({type(exc).__name__}). "
            "Check the service-account credentials and storage bucket."
        ) from exc

    return _firebase_app


def get_db():
    """Return the Firestore client, initialising Firebase if needed."""
    global _firestore_client
    if _firestore_client is None:
        initialize_firebase()
        _firestore_client = firestore.client()
    return _firestore_client


def server_timestamp():
    """Return Firestore's server-timestamp sentinel for created_at fields.

    Using the server clock (instead of the visitor's computer clock)
    keeps creation/scan times consistent for every user.
    """
    return firestore.SERVER_TIMESTAMP


# ---------------------------------------------------------------------------
# Generic Firestore helpers (specific collections are added in later phases)
# ---------------------------------------------------------------------------

def add_document(collection_name: str, data: dict[str, Any], document_id: Optional[str] = None) -> str:
    """Add a document and return its ID."""
    collection = get_db().collection(collection_name)
    if document_id:
        collection.document(document_id).set(data)
        return document_id
    document_ref = collection.add(data)[1]
    return document_ref.id


def get_document(collection_name: str, document_id: str) -> Optional[dict[str, Any]]:
    """Return one document as a dict including ``id``, or ``None``."""
    snapshot = get_db().collection(collection_name).document(document_id).get()
    if not snapshot.exists:
        return None
    document = snapshot.to_dict() or {}
    document["id"] = snapshot.id
    return document


def update_document(collection_name: str, document_id: str, data: dict[str, Any]) -> None:
    """Update fields on an existing Firestore document."""
    get_db().collection(collection_name).document(document_id).update(data)


def delete_document(collection_name: str, document_id: str) -> None:
    """Delete one Firestore document (no error if it is already gone)."""
    get_db().collection(collection_name).document(document_id).delete()


def query_documents(
    collection_name: str,
    filters: Optional[Iterable[tuple[str, str, Any]]] = None,
    order_by: Optional[str] = None,
    descending: bool = False,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Run a simple Firestore query and return documents with IDs.

    ``filters`` is an iterable of ``(field, operator, value)`` tuples,
    for example ``[("user_id", "==", current_user_id)]``. Ownership
    filters are supplied by the calling route, especially from Phase 2
    onwards.
    """
    query = get_db().collection(collection_name)
    for field, operator, value in filters or []:
        query = query.where(field, operator, value)
    if order_by:
        direction = firestore.Query.DESCENDING if descending else firestore.Query.ASCENDING
        query = query.order_by(order_by, direction=direction)
    if limit:
        query = query.limit(limit)

    results: list[dict[str, Any]] = []
    for snapshot in query.stream():
        document = snapshot.to_dict() or {}
        document["id"] = snapshot.id
        results.append(document)
    return results


def increment_field(collection_name: str, document_id: str, field: str, amount: int = 1) -> None:
    """Atomically increment a numeric Firestore field (scan counts)."""
    get_db().collection(collection_name).document(document_id).update(
        {field: firestore.Increment(amount)}
    )


def add_subcollection_document(
    collection_name: str,
    document_id: str,
    subcollection_name: str,
    data: dict[str, Any],
) -> str:
    """Add a document under ``collection/document/subcollection``.

    Used for scan events: ``dynamic_links/{code}/scans/{scan_id}``.
    Keeping scans in a subcollection means deleting or reading one
    dynamic link's analytics never touches another user's data.
    """
    ref = (
        get_db()
        .collection(collection_name)
        .document(document_id)
        .collection(subcollection_name)
        .add(data)[1]
    )
    return ref.id


def list_subcollection_documents(
    collection_name: str,
    document_id: str,
    subcollection_name: str,
    order_by: Optional[str] = None,
    descending: bool = True,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    """List documents from a subcollection, newest first by default."""
    query = (
        get_db()
        .collection(collection_name)
        .document(document_id)
        .collection(subcollection_name)
    )
    if order_by:
        direction = firestore.Query.DESCENDING if descending else firestore.Query.ASCENDING
        query = query.order_by(order_by, direction=direction)
    if limit:
        query = query.limit(limit)

    results: list[dict[str, Any]] = []
    for snapshot in query.stream():
        document = snapshot.to_dict() or {}
        document["id"] = snapshot.id
        results.append(document)
    return results


def delete_subcollection_documents(
    collection_name: str,
    document_id: str,
    subcollection_name: str,
    limit: int = 500,
) -> int:
    """Delete up to ``limit`` documents from a subcollection.

    Firestore does not cascade deletes: removing a dynamic link would
    otherwise leave its scan history orphaned. Returns how many
    documents were deleted.
    """
    documents = list_subcollection_documents(
        collection_name, document_id, subcollection_name, limit=limit
    )
    parent = get_db().collection(collection_name).document(document_id)
    for document in documents:
        parent.collection(subcollection_name).document(document["id"]).delete()
    return len(documents)


# ---------------------------------------------------------------------------
# QR image storage (Firestore documents, free Spark plan)
# ---------------------------------------------------------------------------
# The public ``storage_path`` values look like Storage paths
# (``qr_codes/{user_id}/{qr_id}.png``) so the rest of the app does not
# care where the bytes live. Each image becomes one document in
# ``qr_image_data`` whose ID is the SHA-256 of its storage path.

IMAGE_DATA_COLLECTION = "qr_image_data"
# Firestore documents are limited to about 1 MB; generated QR PNGs are
# a few KB, so this guard should never trigger in normal use.
MAX_IMAGE_BYTES = 900_000


def _image_document_id(storage_path: str) -> str:
    return hashlib.sha256(storage_path.encode("utf-8")).hexdigest()


def _image_ref(storage_path: str):
    return get_db().collection(IMAGE_DATA_COLLECTION).document(
        _image_document_id(storage_path)
    )


def upload_bytes(storage_path: str, content: bytes, content_type: str = "image/png") -> str:
    """Store bytes as a Firestore image document; return the path."""
    if len(content) > MAX_IMAGE_BYTES:
        raise FirebaseConfigurationError(
            "That QR image is unexpectedly large for cloud storage. "
            "Try a smaller size or a simpler logo."
        )
    _image_ref(storage_path).set(
        {
            "storage_path": storage_path,
            "content_type": content_type,
            "data": content,
            "size_bytes": len(content),
            "updated_at": server_timestamp(),
        }
    )
    return storage_path


def upload_png(storage_path: str, png_bytes: bytes) -> str:
    """Store a generated QR PNG in Firestore."""
    return upload_bytes(storage_path, png_bytes, content_type="image/png")


def download_bytes(storage_path: str) -> bytes:
    """Load stored image bytes from Firestore."""
    snapshot = _image_ref(storage_path).get()
    if not snapshot.exists:
        raise FileNotFoundError(f"No stored image for {storage_path}")
    data = (snapshot.to_dict() or {}).get("data")
    if data is None:
        raise FileNotFoundError(f"No stored image for {storage_path}")
    return bytes(data)


def file_exists(storage_path: str) -> bool:
    """Return True when an image document exists."""
    return _image_ref(storage_path).get().exists


def delete_file(storage_path: str) -> bool:
    """Delete a stored image. Returns True if something was deleted."""
    ref = _image_ref(storage_path)
    if not ref.get().exists:
        return False
    ref.delete()
    return True


def get_signed_url(storage_path: str, expiration_minutes: int = 60) -> str:
    """Kept for API compatibility; images have no public URLs.

    QR images are never public: routes check ownership first and then
    stream the bytes from Firestore, so there is no signed URL to hand
    out. ``expiration_minutes`` is accepted (and ignored) so older
    callers do not break.
    """
    raise FirebaseConfigurationError(
        "QR images are served through ownership-checked app routes, "
        "not public signed URLs."
    )


# ---------------------------------------------------------------------------
# Firebase Authentication (users visible in Firebase Console > Auth)
# ---------------------------------------------------------------------------
# Firestore ``users`` documents remain the app's profile records (they
# own the QR codes). Firebase Authentication is the identity registry:
# every person who registers or signs in is mirrored there, so the
# Firebase console shows who signed in, with which provider (email or
# Google) and when they last signed in. All helpers in this section are
# best-effort: an Auth hiccup must never lock a legitimate user out of
# the app, so failures return None/False instead of raising.

IDENTITY_TOOLKIT_URL = "https://identitytoolkit.googleapis.com/v1"


def ensure_auth_user(
    email: str,
    password: Optional[str] = None,
    display_name: Optional[str] = None,
) -> Optional[str]:
    """Return the Firebase Auth UID for ``email``, creating it if needed."""
    try:
        initialize_firebase()
        try:
            user_record = firebase_auth.get_user_by_email(email)
            return user_record.uid
        except firebase_auth.UserNotFoundError:
            pass
        kwargs: dict[str, Any] = {"email": email, "email_verified": False}
        if password:
            kwargs["password"] = password
        if display_name:
            kwargs["display_name"] = display_name
        return firebase_auth.create_user(**kwargs).uid
    except Exception:
        return None


def auth_update_password(auth_uid: str, new_password: str) -> bool:
    """Keep a mirrored Firebase Auth password in sync after a change."""
    try:
        initialize_firebase()
        firebase_auth.update_user(auth_uid, password=new_password)
        return True
    except Exception:
        return False


def _identity_toolkit_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to the Identity Toolkit REST API (server-side only)."""
    if not Config.FIREBASE_API_KEY:
        raise FirebaseNotConfigured("FIREBASE_API_KEY is not set.")
    request = urllib.request.Request(
        f"{IDENTITY_TOOLKIT_URL}/{path}?key={Config.FIREBASE_API_KEY}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Error bodies look like {"error": {"message": "INVALID_PASSWORD"}}
        # and never contain our API key beyond the query string (not read).
        try:
            detail = json.loads(exc.read().decode("utf-8"))["error"]["message"]
        except Exception:
            detail = f"HTTP {exc.code}"
        raise FirebaseConfigurationError(f"Firebase Auth rejected the request ({detail}).") from exc


def record_email_sign_in(email: str, password: str) -> Optional[str]:
    """Verify credentials with Firebase Auth; return the Auth UID.

    Besides verification, this is what makes Firebase Console show an
    up-to-date "last sign-in" time for email/password users.
    """
    try:
        result = _identity_toolkit_post(
            "accounts:signInWithPassword",
            {"email": email, "password": password, "returnSecureToken": True},
        )
        return result.get("localId")
    except Exception:
        return None


def sign_in_with_google_id_token(id_token: str) -> Optional[dict[str, Any]]:
    """Exchange a verified Google ID token for a Firebase Auth user.

    Firebase creates/links the user with the ``google.com`` provider,
    so the person appears in Firebase Console > Authentication with
    the Google provider and a fresh last-sign-in time.
    """
    try:
        result = _identity_toolkit_post(
            "accounts:signInWithIdp",
            {
                "postBody": f"id_token={id_token}&providerId=google.com",
                "requestUri": Config.BASE_URL,
                "returnSecureToken": True,
                "returnIdpCredential": True,
            },
        )
    except Exception:
        return None
    if not result.get("localId"):
        return None
    return {
        "uid": result["localId"],
        "email": (result.get("email") or "").lower(),
        "name": result.get("fullName") or "",
    }


# ---------------------------------------------------------------------------
# Activity log ("who did what", visible in Firestore + dashboard)
# ---------------------------------------------------------------------------

ACTIVITY_COLLECTION = "activity_log"


def log_activity(user_id: str, action: str, detail: str = "") -> None:
    """Record one user action in Firestore. Never raises.

    Actions like ``auth.login`` or ``qr.create`` (with a short human
    detail) land in the ``activity_log`` collection, so account
    activity can be audited in the Firebase console and shown to the
    user on the dashboard. Passwords and QR payloads are never logged.
    """
    if not user_id:
        return
    try:
        add_document(
            ACTIVITY_COLLECTION,
            {
                "user_id": user_id,
                "action": action,
                "detail": detail[:200],
                "created_at": server_timestamp(),
            },
        )
    except Exception:
        pass


def get_recent_activity(user_id: str, limit: int = 8) -> list[dict[str, Any]]:
    """Return a user's most recent activity entries, newest first.

    Sorting happens in Python on purpose: a Firestore query combining
    the ``user_id`` filter with ``order_by("created_at")`` would need
    a composite index, which a fresh free-plan project does not have.
    A user's own activity list is small, so this stays cheap.
    """
    try:
        rows = query_documents(
            ACTIVITY_COLLECTION,
            filters=[("user_id", "==", user_id)],
            limit=100,
        )
    except Exception:
        return []

    def _sort_key(row: dict[str, Any]):
        created = row.get("created_at")
        # Firestore timestamps are datetime-like; anything else sorts last.
        return created.timestamp() if hasattr(created, "timestamp") else 0

    rows.sort(key=_sort_key, reverse=True)
    return rows[:limit]


def _reset_for_testing() -> None:
    """Clear cached Firebase clients. Used by the Phase 8 test suite."""
    global _firebase_app, _firestore_client
    _firestore_client = None
    if _firebase_app is not None:
        try:
            firebase_admin.delete_app(_firebase_app)
        except Exception:
            pass
    _firebase_app = None
