"""
Application configuration.

Secrets are NEVER hard-coded here. They are read from environment
variables (see .env.example). Copy .env.example to .env for local use
and set the same variables in the Render dashboard for deployment.

Firebase is optional at boot time: if its environment variables are
missing or invalid, the application starts in an honest *Setup Mode*
instead of pretending that cloud storage/authentication work. As soon
as valid credentials are supplied, cloud features are enabled with no
code changes.
"""

import json
import os

from dotenv import load_dotenv

# Load variables from a local .env file if one exists.
# On Render there is no .env file - variables come from the dashboard.
load_dotenv()


class Config:
    """Base configuration shared by every environment."""

    # Used by Flask to sign session cookies. Must be a long random
    # string in production; the fallback is only for first local runs.
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

    # --- Session cookie hardening (Phase 2) ---------------------------
    # The session cookie holds only a signed user id - never a password.
    SESSION_COOKIE_HTTPONLY = True  # JavaScript cannot read the cookie
    SESSION_COOKIE_SAMESITE = "Lax"  # reduces cross-site request forgery risk
    # Set SESSION_COOKIE_SECURE=1 on Render (HTTPS). Left off locally so
    # login also works over http://127.0.0.1 during development.
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 7  # 7 days, in seconds

    # Largest accepted request (logo uploads). The QR service enforces
    # the stricter 2 MB logo limit itself; this stops huge uploads early.
    MAX_CONTENT_LENGTH = 3 * 1024 * 1024

    # Public base URL of the deployed app, e.g.
    # https://cloud-qr-generator.onrender.com
    # Dynamic QR codes encode {BASE_URL}/r/<code>, so this must be
    # correct in production (Phase 5).
    BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:5000").rstrip("/")

    # --- Firebase -----------------------------------------------------
    # Optional: name of a Firebase Storage bucket, e.g.
    # "my-project.appspot.com". QR images are stored in Firestore (see
    # firebase_service.py), so this is NOT required on the free plan;
    # it is only passed to the Admin SDK when actually set.
    FIREBASE_STORAGE_BUCKET = os.environ.get("FIREBASE_STORAGE_BUCKET", "").strip()

    # The whole Firebase service-account JSON pasted as ONE env var.
    # This is the recommended way on Render, where you cannot easily
    # upload a credentials file. Never commit the real value to Git.
    FIREBASE_CREDENTIALS_JSON = os.environ.get("FIREBASE_CREDENTIALS_JSON", "").strip()

    # Optional local alternative: path to a service-account JSON file.
    # Useful on your own machine; do not use/commit this file on Render.
    FIREBASE_CREDENTIALS_FILE = os.environ.get("FIREBASE_CREDENTIALS_FILE", "").strip()

    # --- Firebase Authentication + Google Sign-In ----------------------
    # Web API key of the Firebase project (Project settings > General).
    # Used ONLY by the server to talk to the Identity Toolkit REST API
    # (records sign-ins so users appear in Firebase Console >
    # Authentication with provider + last sign-in time). It is not a
    # service-account secret, but we still keep it out of frontend code.
    FIREBASE_API_KEY = os.environ.get("FIREBASE_API_KEY", "").strip()

    # Google OAuth 2.0 web client (server-side "Continue with Google").
    # These are the Firebase project's auto-created web OAuth client
    # credentials with this app's callback URI added. The secret is a
    # real secret: env var only, never in code/frontend.
    GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()


# Keys that must exist inside a Firebase service-account JSON document.
_REQUIRED_CREDENTIAL_KEYS = {"type", "project_id", "private_key", "client_email"}


def load_credentials_dict() -> dict:
    """Return the service-account credentials as a dict.

    Reads ``FIREBASE_CREDENTIALS_JSON`` first, then the optional
    ``FIREBASE_CREDENTIALS_FILE``. Raises ``ValueError`` with a safe,
    beginner-friendly message when credentials exist but are malformed.
    The returned value contains secrets and must never be logged or
    sent to a browser.
    """
    raw_json = Config.FIREBASE_CREDENTIALS_JSON
    if raw_json:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "FIREBASE_CREDENTIALS_JSON is not valid JSON. Paste the "
                "entire service-account file as one single-line value."
            ) from exc
        if not isinstance(data, dict):
            raise ValueError("FIREBASE_CREDENTIALS_JSON must be a JSON object.")
        return data

    credentials_file = Config.FIREBASE_CREDENTIALS_FILE
    if credentials_file:
        try:
            with open(credentials_file, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError as exc:
            raise ValueError(
                "FIREBASE_CREDENTIALS_FILE points to a file that does not exist."
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError("The Firebase credentials file is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("The Firebase credentials file must contain a JSON object.")
        return data

    return {}


def get_missing_firebase_settings() -> list[str]:
    """Return the names of Firebase settings that are missing/invalid.

    This function deliberately checks only local configuration shape. It
    does not make a network request and therefore cannot prove Firebase
    itself is reachable; the ``/health?deep=1`` check does that.
    """
    missing: list[str] = []

    # FIREBASE_STORAGE_BUCKET is intentionally not required: QR image
    # bytes are stored in Firestore documents (free Spark plan).
    if not Config.FIREBASE_CREDENTIALS_JSON and not Config.FIREBASE_CREDENTIALS_FILE:
        missing.append("FIREBASE_CREDENTIALS_JSON (or FIREBASE_CREDENTIALS_FILE)")
        return missing

    try:
        credentials = load_credentials_dict()
    except ValueError:
        missing.append("valid Firebase service-account credentials")
        return missing

    absent_keys = sorted(_REQUIRED_CREDENTIAL_KEYS - set(credentials))
    if absent_keys:
        missing.append("service-account keys: " + ", ".join(absent_keys))
    if credentials.get("type") != "service_account":
        missing.append("service-account type must be 'service_account'")

    return missing


def is_firebase_configured() -> bool:
    """True only when all required Firebase settings look usable."""
    return not get_missing_firebase_settings()


def is_google_auth_configured() -> bool:
    """True when "Continue with Google" can be offered (OAuth + API key)."""
    return bool(
        Config.GOOGLE_OAUTH_CLIENT_ID
        and Config.GOOGLE_OAUTH_CLIENT_SECRET
        and Config.FIREBASE_API_KEY
    )
