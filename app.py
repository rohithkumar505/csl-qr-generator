"""
CSL QR Generator with Dynamic QR Management
----------------------------------------------------------
Entry point for the Flask application.

Phase 1: Firebase configuration layer, Setup Mode, /health.
Phase 2: user authentication (register / login / logout), server-side
sessions, password hashing and per-user data isolation helpers.
QR generation, dynamic QRs, analytics and the full SaaS UI arrive in
later phases.
"""

import base64
import io
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from html import escape
from typing import Optional

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

import firebase_service
import qr_service
import validators
from config import Config, is_google_auth_configured

USERS_COLLECTION = "users"
QR_CODES_COLLECTION = "qr_codes"
DYNAMIC_LINKS_COLLECTION = "dynamic_links"

# POST endpoints exempt from CSRF validation. The preview endpoint is
# stateless (it only renders the caller's own input as a PNG), and the
# token check would add friction without protecting any state.
CSRF_EXEMPT_ENDPOINTS = {"qr_preview"}


def _get_csrf_token() -> str:
    """Return this session's CSRF token, creating it on first use."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


# ---------------------------------------------------------------------------
# Authentication helpers
# ---------------------------------------------------------------------------

def get_current_user() -> Optional[dict]:
    """Return the signed-in user's Firestore document, or ``None``.

    The session cookie stores only the user's ID. The user record is
    loaded from Firestore (and cached on Flask's ``g`` for this one
    request), so every protected page works with fresh account data.
    """
    if hasattr(g, "current_user"):
        return g.current_user

    user = None
    user_id = session.get("user_id")
    if user_id and firebase_service.is_firebase_configured():
        try:
            user = firebase_service.get_document(USERS_COLLECTION, user_id)
        except firebase_service.FirebaseNotConfigured:
            user = None
        if user is None:
            # Account no longer exists - clear the stale session.
            session.clear()

    g.current_user = user
    return user


def login_required(view):
    """Redirect anonymous visitors to the login page.

    Use as ``@login_required`` under a route. The ``next`` parameter is
    validated by :func:`_safe_next_url` so it cannot be abused as an
    open redirect to another website.
    """

    @wraps(view)
    def wrapped_view(**kwargs):
        if get_current_user() is None:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        return view(**kwargs)

    return wrapped_view


def get_owned_document(collection_name: str, document_id: str) -> Optional[dict]:
    """Return a document only when it belongs to the signed-in user.

    This is the per-user isolation rule for the whole project: QR codes,
    dynamic links and analytics (Phases 4-6) are fetched through a check
    like this, so changing an ID in the URL can never reveal another
    user's data. Returns ``None`` for missing *and* foreign documents,
    so routes can respond with one safe 404.
    """
    user = get_current_user()
    if user is None or not document_id:
        return None
    document = firebase_service.get_document(collection_name, document_id)
    if document is None or document.get("user_id") != user["id"]:
        return None
    return document


def _safe_next_url(candidate: Optional[str]) -> str:
    """Return a local redirect target, falling back to the dashboard."""
    if candidate and candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return url_for("dashboard")


def _start_session(user: dict) -> None:
    """Start a fresh signed-in session (clears any previous session)."""
    session.clear()  # prevents session-fixation issues
    session.permanent = True
    session["user_id"] = user["id"]
    g.current_user = user


def _find_user_by_email(email: str) -> Optional[dict]:
    users = firebase_service.query_documents(
        USERS_COLLECTION, filters=[("email", "==", email)], limit=1
    )
    return users[0] if users else None


# ---------------------------------------------------------------------------
# QR generation helpers (Phase 3)
# ---------------------------------------------------------------------------

def _qr_form_fields() -> dict:
    """Collect QR form fields as a plain dictionary for qr_service."""
    return {key: value for key, value in request.form.items()}


def _uploaded_logo_bytes() -> Optional[bytes]:
    """Return uploaded logo bytes, or None when no logo was chosen."""
    logo = request.files.get("logo")
    if logo is None or not logo.filename:
        return None
    return logo.read()


def _generate_preview_response():
    """Shared logic for the live-preview API (used by generate.html)."""
    try:
        payload, png_bytes = qr_service.generate_qr_from_fields(
            qr_type=request.form.get("qr_type", ""),
            fields=_qr_form_fields(),
            foreground=request.form.get("foreground", "#111827"),
            background=request.form.get("background", "#ffffff"),
            size=request.form.get("size", 512),
            logo_bytes=_uploaded_logo_bytes(),
        )
    except qr_service.QRValidationError as error:
        return jsonify({"error": "validation_error", "message": str(error)}), 400

    encoded = base64.b64encode(png_bytes).decode("ascii")
    return jsonify(
        {
            "qr_type": request.form.get("qr_type", ""),
            "image_base64": encoded,
            "data_url": f"data:image/png;base64,{encoded}",
            # The payload is the user's own input echoed back so the UI
            # can show exactly what the QR contains. It is never logged.
            "payload": payload,
        }
    )


def _content_summary(qr_type: str, fields: dict, payload: str) -> str:
    """Return a safe, human-readable description of what a QR contains.

    Used in history/search. Wi-Fi passwords and other sensitive field
    values are deliberately never included in this summary.
    """
    qr_type = (qr_type or "").lower()
    if qr_type == "wifi":
        return f"Wi-Fi network: {fields.get('wifi_ssid', '').strip() or 'Unnamed network'}"
    if qr_type == "vcard":
        name = f"{fields.get('first_name', '')} {fields.get('last_name', '')}".strip()
        return f"Contact: {name}" if name else "Contact card"
    if qr_type == "url":
        return fields.get("url", "").strip() or payload
    if qr_type == "email":
        return f"Email to {fields.get('email', '').strip()}"
    if qr_type == "phone":
        return f"Phone {fields.get('phone', '').strip()}"
    summary = payload.replace("\r", " ").replace("\n", " ").strip()
    return summary[:120]


def _clean_title(raw_title: str, qr_type: str) -> str:
    title = re.sub(r"\s+", " ", (raw_title or "").strip())[:100]
    if title:
        return title
    labels = {
        "url": "Website QR",
        "text": "Text QR",
        "email": "Email QR",
        "phone": "Phone QR",
        "wifi": "Wi-Fi QR",
        "vcard": "Contact QR",
    }
    return labels.get((qr_type or "").lower(), "QR Code")


def _coerce_datetime(value) -> Optional[datetime]:
    """Best-effort conversion of Firestore/string timestamps to datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _prepare_qr_for_display(document: dict) -> dict:
    """Copy a QR document and add display-friendly fields for templates."""
    item = dict(document)
    created = _coerce_datetime(item.get("created_at"))
    item["created_display"] = created.strftime("%d %b %Y, %I:%M %p") if created else "Date unavailable"
    item["created_sort"] = created or datetime.min.replace(tzinfo=timezone.utc)
    item["type_label"] = {
        "url": "Website URL",
        "text": "Plain Text",
        "email": "Email",
        "phone": "Phone",
        "wifi": "Wi-Fi",
        "vcard": "Contact (vCard)",
        "dynamic": "Dynamic QR",
    }.get(item.get("qr_type", ""), item.get("qr_type", "QR"))
    return item


def _save_static_qr(user: dict) -> tuple[dict, bytes]:
    """Generate, upload and record one static QR for ``user``.

    Order matters: upload the PNG first, then write Firestore metadata.
    If metadata writing fails, the uploaded blob is removed again so
    Image data and metadata in Firestore do not silently drift apart.
    """
    fields = _qr_form_fields()
    qr_type = request.form.get("qr_type", "").lower()
    payload, png_bytes = qr_service.generate_qr_from_fields(
        qr_type=qr_type,
        fields=fields,
        foreground=request.form.get("foreground", "#111827"),
        background=request.form.get("background", "#ffffff"),
        size=request.form.get("size", 512),
        logo_bytes=_uploaded_logo_bytes(),
    )

    qr_id = uuid.uuid4().hex
    storage_path = f"qr_codes/{user['id']}/{qr_id}.png"
    firebase_service.upload_png(storage_path, png_bytes)

    document = {
        "user_id": user["id"],
        "title": _clean_title(request.form.get("title", ""), qr_type),
        "qr_type": qr_type,
        "payload": payload,
        "content_summary": _content_summary(qr_type, fields, payload),
        "foreground": request.form.get("foreground", "#111827").lower(),
        "background": request.form.get("background", "#ffffff").lower(),
        "size": qr_service.validate_size(request.form.get("size", 512)),
        "storage_path": storage_path,
        "is_dynamic": False,
        "dynamic_code": None,
        "created_at": firebase_service.server_timestamp(),
        "updated_at": firebase_service.server_timestamp(),
    }
    try:
        firebase_service.add_document(QR_CODES_COLLECTION, document, document_id=qr_id)
    except Exception:
        # Keep cloud storage honest: no orphan image without metadata.
        try:
            firebase_service.delete_file(storage_path)
        except Exception:
            pass
        raise

    document["id"] = qr_id
    return document, png_bytes


def _generate_short_code() -> str:
    """Return a random, URL-safe short code for a dynamic QR.

    ``secrets`` is Python's cryptographically secure random module.
    Eight characters from token_urlsafe give billions of combinations,
    and creation still checks Firestore for a collision before use.
    """
    return secrets.token_urlsafe(6)[:8]


def _normalise_destination(raw_destination: str) -> str:
    """Validate/normalise a dynamic destination (http/https only)."""
    return qr_service.build_url_payload({"url": raw_destination or ""})


def _redirect_url(short_code: str) -> str:
    base_url = (Config.BASE_URL or "").rstrip("/")
    return f"{base_url}/r/{short_code}"


def _create_dynamic_qr(user: dict) -> tuple[dict, dict]:
    """Create a dynamic QR image, its QR record and its redirect link."""
    destination = _normalise_destination(request.form.get("destination_url", ""))
    title = _clean_title(request.form.get("title", ""), "dynamic")
    if title == "QR Code":
        title = "Dynamic QR"

    short_code = None
    for _attempt in range(5):
        candidate = _generate_short_code()
        if firebase_service.get_document(DYNAMIC_LINKS_COLLECTION, candidate) is None:
            short_code = candidate
            break
    if short_code is None:
        raise qr_service.QRValidationError("Could not create a unique dynamic code. Please try again.")

    redirect_url = _redirect_url(short_code)
    png_bytes = qr_service.generate_qr_png(
        redirect_url,
        foreground=request.form.get("foreground", "#111827"),
        background=request.form.get("background", "#ffffff"),
        size=request.form.get("size", 512),
        logo_bytes=_uploaded_logo_bytes(),
    )

    qr_id = uuid.uuid4().hex
    storage_path = f"qr_codes/{user['id']}/{qr_id}.png"
    firebase_service.upload_png(storage_path, png_bytes)

    qr_document = {
        "user_id": user["id"],
        "title": title,
        "qr_type": "dynamic",
        "payload": redirect_url,
        "content_summary": f"Dynamic QR → {destination}",
        "foreground": request.form.get("foreground", "#111827").lower(),
        "background": request.form.get("background", "#ffffff").lower(),
        "size": qr_service.validate_size(request.form.get("size", 512)),
        "storage_path": storage_path,
        "is_dynamic": True,
        "dynamic_code": short_code,
        "created_at": firebase_service.server_timestamp(),
        "updated_at": firebase_service.server_timestamp(),
    }
    link_document = {
        "user_id": user["id"],
        "qr_id": qr_id,
        "title": title,
        "destination_url": destination,
        "redirect_url": redirect_url,
        "is_active": True,
        "scan_count": 0,
        "created_at": firebase_service.server_timestamp(),
        "updated_at": firebase_service.server_timestamp(),
    }

    try:
        firebase_service.add_document(QR_CODES_COLLECTION, qr_document, document_id=qr_id)
        firebase_service.add_document(
            DYNAMIC_LINKS_COLLECTION, link_document, document_id=short_code
        )
    except Exception:
        # Roll back in reverse order so a failed creation leaves no
        # half-created QR record or orphan image behind.
        try:
            firebase_service.delete_document(QR_CODES_COLLECTION, qr_id)
        except Exception:
            pass
        try:
            firebase_service.delete_file(storage_path)
        except Exception:
            pass
        raise

    qr_document["id"] = qr_id
    link_document["id"] = short_code
    return link_document, qr_document


def _delete_saved_qr(document: dict) -> bool:
    """Delete a QR image, its record and (for dynamic QRs) its link/scans.

    Returns True when the stored image could not be removed, so the
    caller can warn the user.
    """
    storage_warning = False
    try:
        firebase_service.delete_file(document["storage_path"])
    except Exception:
        storage_warning = True

    if document.get("is_dynamic") and document.get("dynamic_code"):
        code = document["dynamic_code"]
        try:
            firebase_service.delete_subcollection_documents(
                DYNAMIC_LINKS_COLLECTION, code, "scans"
            )
        except Exception:
            pass
        try:
            firebase_service.delete_document(DYNAMIC_LINKS_COLLECTION, code)
        except Exception:
            pass

    firebase_service.delete_document(QR_CODES_COLLECTION, document["id"])
    return storage_warning


def _daily_scan_counts(scan_times: list[datetime], days: int = 30) -> list[dict]:
    """Group scan datetimes into the last ``days`` days for the chart.

    Returns oldest-to-newest entries with a label, a count, and a bar
    height percentage relative to the busiest day (for CSS rendering).
    """
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)
    counts = {start + timedelta(days=offset): 0 for offset in range(days)}
    for moment in scan_times:
        day = moment.astimezone(timezone.utc).date()
        if day in counts:
            counts[day] += 1

    busiest = max(counts.values(), default=0) or 1
    return [
        {
            "date": day.isoformat(),
            "label": day.strftime("%d %b"),
            "count": count,
            "height": max(4, round(count / busiest * 100)) if count else 2,
        }
        for day, count in counts.items()
    ]


def _load_scans(short_code: str, limit: int = 1000) -> list[dict]:
    """Load scan events for one dynamic link, newest first.

    Each scan stores only ``scanned_at`` (Phase 5) - no IP address or
    other personally identifiable information is ever recorded.
    """
    scans = firebase_service.list_subcollection_documents(
        DYNAMIC_LINKS_COLLECTION,
        short_code,
        "scans",
        order_by="scanned_at",
        descending=True,
        limit=limit,
    )
    prepared = []
    for scan in scans:
        moment = _coerce_datetime(scan.get("scanned_at"))
        item = dict(scan)
        item["scanned_display"] = (
            moment.strftime("%d %b %Y, %I:%M %p") if moment else "Time unavailable"
        )
        item["scanned_sort"] = moment
        prepared.append(item)
    # Sorting again in Python keeps behaviour identical with Firestore
    # server timestamps and with simple test doubles.
    prepared.sort(key=lambda item: item["scanned_sort"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return prepared


# ---------------------------------------------------------------------------
# Application factory and routes
# ---------------------------------------------------------------------------

def create_app() -> Flask:
    """Application factory."""
    app = Flask(__name__)
    app.config.from_object(Config)

    @app.context_processor
    def inject_template_globals():
        """Safe values available to every template (never any secrets)."""
        status = firebase_service.get_firebase_status()
        return {
            "firebase_configured": status["configured"],
            "firebase_mode": status["mode"],
            "firebase_missing_settings": status["missing_settings"],
            "current_user": get_current_user() if firebase_service.is_firebase_configured() else None,
            "google_auth_enabled": is_google_auth_configured(),
            "csrf_token": _get_csrf_token(),
        }

    @app.before_request
    def validate_csrf_token():
        """Reject state-changing POSTs that lack the session CSRF token.

        Every form rendered by this app includes the hidden token; a
        malicious third-party site cannot read it, so it cannot forge a
        valid submission using a logged-in victim's browser.
        """
        if request.method != "POST" or request.endpoint in CSRF_EXEMPT_ENDPOINTS:
            return None
        expected = session.get("_csrf_token", "")
        supplied = request.form.get("csrf_token", "")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            if request.path.startswith("/api/"):
                return jsonify({"error": "csrf_failed", "message": "Invalid or missing CSRF token."}), 400
            abort(400, description="Invalid or missing CSRF token.")
        return None

    @app.after_request
    def add_security_headers(response):
        """Browser security headers applied to every response."""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "img-src 'self' data: blob:; "
            "style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
            "font-src 'self' https://fonts.gstatic.com; "
            "script-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        if request.is_secure or app.config.get("SESSION_COOKIE_SECURE"):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.errorhandler(404)
    def handle_404(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "not_found"}), 404
        return render_template("error.html", code=404, title="Page not found",
                               message="The page you are looking for does not exist."), 404

    @app.errorhandler(413)
    def handle_413(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "file_too_large", "message": "Upload is too large (maximum 3 MB)."}), 413
        return render_template("error.html", code=413, title="File too large",
                               message="That upload is too large. Logos must be 2 MB or smaller."), 413

    @app.errorhandler(500)
    def handle_500(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "server_error"}), 500
        return render_template("error.html", code=500, title="Something went wrong",
                               message="An unexpected error occurred. Please try again."), 500

    @app.errorhandler(firebase_service.FirebaseNotConfigured)
    def handle_firebase_not_configured(error):
        message = (
            "Firebase is not configured yet. Add the settings from "
            ".env.example to .env (local) or the Render dashboard, then restart."
        )
        if request.path.startswith("/api/"):
            return jsonify({"error": "firebase_not_configured", "message": message}), 503
        return f"<h1>Setup required</h1><p>{escape(message)}</p>", 503

    # -- Public pages ---------------------------------------------------

    @app.get("/favicon.ico")
    def favicon():
        """Serve the brand icon at the path browsers request by default."""
        return redirect(url_for("static", filename="images/favicon.png"), code=307)

    @app.get("/")
    def index():
        """Public landing page (signed-in users go to the dashboard)."""
        if get_current_user() is not None:
            return redirect(url_for("dashboard"))
        return render_template("index.html")

    @app.get("/health")
    def health():
        """Health/status endpoint. ``?deep=1`` does a real Firestore read."""
        deep = request.args.get("deep", "").lower() in {"1", "true", "yes"}
        firebase_status = firebase_service.get_firebase_status(deep=deep)
        payload = {
            "app": "ok",
            "service": "cloud-qr-generator",
            "phase": 9,
            "mode": firebase_status["mode"],
            "firebase": firebase_status,
        }
        status_code = 200
        if deep and firebase_status["configured"] and not firebase_status["connection_ok"]:
            status_code = 503
        return jsonify(payload), status_code

    # -- Authentication (Phase 2) ---------------------------------------

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if get_current_user() is not None:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            if not firebase_service.is_firebase_configured():
                flash(
                    "Registration needs Firebase. Finish the setup in .env first "
                    "(see README), then try again.",
                    "error",
                )
                return render_template("register.html"), 503

            name, name_errors = validators.validate_name(request.form.get("name", ""))
            email, email_errors = validators.validate_email(request.form.get("email", ""))
            password_errors = validators.validate_password(
                request.form.get("password", ""),
                request.form.get("confirm_password", ""),
            )
            errors = name_errors + email_errors + password_errors
            if errors:
                for error in errors:
                    flash(error, "error")
                return render_template("register.html", name=name, email=email), 400

            if _find_user_by_email(email) is not None:
                # One generic message: do not reveal more than necessary.
                flash("An account with this email already exists. Please log in.", "error")
                return render_template("register.html", name=name, email=email), 400

            user_id = firebase_service.add_document(
                USERS_COLLECTION,
                {
                    "name": name,
                    "email": email,
                    # Only the hash is stored - never the plain password.
                    "password_hash": generate_password_hash(request.form["password"]),
                    "created_at": firebase_service.server_timestamp(),
                    "updated_at": firebase_service.server_timestamp(),
                },
            )
            # Mirror the account into Firebase Authentication so the
            # person is visible in Firebase Console > Authentication.
            auth_uid = firebase_service.ensure_auth_user(
                email, password=request.form["password"], display_name=name
            )
            profile_updates = {
                "auth_provider": "password",
                "last_login_at": firebase_service.server_timestamp(),
            }
            if auth_uid:
                profile_updates["auth_uid"] = auth_uid
            firebase_service.update_document(USERS_COLLECTION, user_id, profile_updates)
            user = firebase_service.get_document(USERS_COLLECTION, user_id)
            _start_session(user)
            firebase_service.log_activity(
                user_id, "auth.register", "Account created with email & password"
            )
            flash(f"Welcome, {name}! Your account is ready.", "success")
            return redirect(url_for("dashboard"))

        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if get_current_user() is not None:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            if not firebase_service.is_firebase_configured():
                flash(
                    "Login needs Firebase. Finish the setup in .env first "
                    "(see README), then try again.",
                    "error",
                )
                return render_template("login.html"), 503

            email = validators.normalize_email(request.form.get("email", ""))
            password = request.form.get("password", "")
            user = _find_user_by_email(email) if email else None

            # Same message for "no such user" and "wrong password" so
            # the form cannot be used to discover registered emails.
            if user is None or not check_password_hash(user.get("password_hash", ""), password):
                if user is not None and user.get("auth_provider") == "google" and not user.get("password_hash"):
                    flash(
                        "This account uses Google sign-in. Please use "
                        "\"Continue with Google\" below.",
                        "error",
                    )
                else:
                    flash("Invalid email or password.", "error")
                return render_template("login.html", email=email), 401

            # Mirror into Firebase Authentication (creating the Auth
            # record for pre-Auth accounts) and record the sign-in so
            # Firebase Console shows provider + last sign-in time.
            auth_uid = user.get("auth_uid") or firebase_service.ensure_auth_user(
                email, password=password, display_name=user.get("name")
            )
            recorded_uid = firebase_service.record_email_sign_in(email, password)
            login_updates = {
                "auth_provider": user.get("auth_provider") or "password",
                "last_login_at": firebase_service.server_timestamp(),
            }
            if recorded_uid or auth_uid:
                login_updates["auth_uid"] = recorded_uid or auth_uid
            firebase_service.update_document(USERS_COLLECTION, user["id"], login_updates)

            _start_session(user)
            firebase_service.log_activity(
                user["id"], "auth.login", "Signed in with email & password"
            )
            flash(f"Welcome back, {user.get('name', '')}!", "success")
            return redirect(_safe_next_url(request.args.get("next")))

        return render_template("login.html")

    # -- Google Sign-In (Firebase Authentication) -----------------------
    # Server-side OAuth 2.0 flow: no Google/Firebase JavaScript SDK is
    # loaded in the browser, so the strict CSP stays intact. Google
    # verifies the identity, Firebase Authentication records the user
    # (google.com provider + last sign-in), and Firestore keeps the
    # app profile that owns the QR codes.

    @app.get("/auth/google")
    def google_login():
        """Send the visitor to Google's account chooser."""
        if get_current_user() is not None:
            return redirect(url_for("dashboard"))
        if not firebase_service.is_firebase_configured() or not is_google_auth_configured():
            flash("Google sign-in is not configured yet.", "error")
            return redirect(url_for("login"))
        state = secrets.token_urlsafe(24)
        session["google_oauth_state"] = state
        params = {
            "client_id": Config.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": f"{Config.BASE_URL}/auth/google/callback",
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
        return redirect(
            "https://accounts.google.com/o/oauth2/v2/auth?"
            + urllib.parse.urlencode(params)
        )

    @app.get("/auth/google/callback")
    def google_callback():
        """Handle Google's redirect, then sign in via Firebase Auth."""
        def fail(message: str):
            flash(message, "error")
            return redirect(url_for("login"))

        if request.args.get("error") or not request.args.get("code"):
            return fail("Google sign-in was cancelled. Please try again.")
        expected_state = session.pop("google_oauth_state", "")
        if not expected_state or request.args.get("state") != expected_state:
            return fail("Google sign-in could not be verified. Please try again.")
        if not is_google_auth_configured():
            return fail("Google sign-in is not configured yet.")

        # 1) Exchange the one-time code for a Google ID token.
        try:
            token_request = urllib.request.Request(
                "https://oauth2.googleapis.com/token",
                data=urllib.parse.urlencode(
                    {
                        "code": request.args["code"],
                        "client_id": Config.GOOGLE_OAUTH_CLIENT_ID,
                        "client_secret": Config.GOOGLE_OAUTH_CLIENT_SECRET,
                        "redirect_uri": f"{Config.BASE_URL}/auth/google/callback",
                        "grant_type": "authorization_code",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(token_request, timeout=20) as response:
                id_token = json.loads(response.read().decode("utf-8")).get("id_token", "")
        except Exception:
            return fail("Could not complete Google sign-in. Please try again.")
        if not id_token:
            return fail("Could not complete Google sign-in. Please try again.")

        # 2) Let Google itself verify the token (signature, expiry,
        #    audience must be our OAuth client, email must be verified).
        try:
            with urllib.request.urlopen(
                "https://oauth2.googleapis.com/tokeninfo?"
                + urllib.parse.urlencode({"id_token": id_token}),
                timeout=20,
            ) as response:
                token_info = json.loads(response.read().decode("utf-8"))
        except Exception:
            return fail("Google sign-in could not be verified. Please try again.")
        if (
            token_info.get("aud") != Config.GOOGLE_OAUTH_CLIENT_ID
            or token_info.get("email_verified") != "true"
            or not token_info.get("email")
        ):
            return fail("Google sign-in could not be verified. Please try again.")

        # 3) Register/sign in the identity with Firebase Authentication,
        #    so the user appears in Firebase Console (Google provider).
        profile = firebase_service.sign_in_with_google_id_token(id_token)
        if profile is None or not profile.get("email"):
            return fail("Firebase could not sign you in with Google. Please try again.")
        email = profile["email"]

        # 4) Find or create the Firestore profile that owns QR codes.
        user = _find_user_by_email(email)
        if user is None:
            user_id = firebase_service.add_document(
                USERS_COLLECTION,
                {
                    "name": profile.get("name") or email.split("@")[0],
                    "email": email,
                    # Google accounts have no local password.
                    "password_hash": "",
                    "auth_provider": "google",
                    "auth_uid": profile["uid"],
                    "created_at": firebase_service.server_timestamp(),
                    "updated_at": firebase_service.server_timestamp(),
                    "last_login_at": firebase_service.server_timestamp(),
                },
            )
            user = firebase_service.get_document(USERS_COLLECTION, user_id)
            action, detail = "auth.google_register", "Account created with Google"
        else:
            link_updates = {
                "auth_uid": profile["uid"],
                "last_login_at": firebase_service.server_timestamp(),
            }
            if not user.get("password_hash"):
                link_updates["auth_provider"] = "google"
            firebase_service.update_document(USERS_COLLECTION, user["id"], link_updates)
            action, detail = "auth.google_login", "Signed in with Google"

        _start_session(user)
        firebase_service.log_activity(user["id"], action, detail)
        flash(f"Welcome, {user.get('name', '')}! You are signed in with Google.", "success")
        return redirect(url_for("dashboard"))

    @app.post("/logout")
    def logout():
        user = get_current_user()
        if user is not None:
            firebase_service.log_activity(user["id"], "auth.logout", "Signed out")
        session.clear()
        g.current_user = None
        flash("You have been logged out.", "success")
        return redirect(url_for("login"))

    @app.get("/dashboard")
    @login_required
    def dashboard():
        """Dashboard with real counts from Firestore (Phase 7)."""
        user = get_current_user()
        qr_documents = firebase_service.query_documents(
            QR_CODES_COLLECTION, filters=[("user_id", "==", user["id"])]
        )
        dynamic_links = firebase_service.query_documents(
            DYNAMIC_LINKS_COLLECTION, filters=[("user_id", "==", user["id"])]
        )

        recent = [_prepare_qr_for_display(doc) for doc in qr_documents]
        recent.sort(key=lambda item: item["created_sort"], reverse=True)

        activity = []
        for entry in firebase_service.get_recent_activity(user["id"], limit=6):
            item = dict(entry)
            when = _coerce_datetime(item.get("created_at"))
            item["when_display"] = (
                when.strftime("%d %b %Y, %I:%M %p") if when else "Just now"
            )
            activity.append(item)

        stats = {
            "total_qr": len(qr_documents),
            "static_qr": sum(1 for doc in qr_documents if not doc.get("is_dynamic")),
            "dynamic_qr": sum(1 for doc in qr_documents if doc.get("is_dynamic")),
            "total_scans": sum(int(link.get("scan_count") or 0) for link in dynamic_links),
            "active_dynamic": sum(1 for link in dynamic_links if link.get("is_active", True)),
        }
        return render_template(
            "dashboard.html",
            user=user,
            stats=stats,
            recent_qrs=recent[:5],
            recent_activity=activity,
        )

    # -- Profile / Settings (Phase 7) --------------------------------------

    @app.get("/settings")
    @login_required
    def settings():
        user = get_current_user()
        created = _coerce_datetime(user.get("created_at"))
        profile = dict(user)
        profile["member_since"] = created.strftime("%d %b %Y") if created else "Not available"
        return render_template("settings.html", user=profile)

    @app.post("/settings/profile")
    @login_required
    def settings_profile():
        user = get_current_user()
        name, errors = validators.validate_name(request.form.get("name", ""))
        if errors:
            for error in errors:
                flash(error, "error")
            return redirect(url_for("settings")), 400

        firebase_service.update_document(
            USERS_COLLECTION,
            user["id"],
            {"name": name, "updated_at": firebase_service.server_timestamp()},
        )
        g.current_user = {**user, "name": name}
        flash("Profile updated.", "success")
        return redirect(url_for("settings"))

    @app.post("/settings/password")
    @login_required
    def settings_password():
        user = get_current_user()
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not check_password_hash(user.get("password_hash", ""), current_password):
            flash("Your current password is incorrect.", "error")
            return redirect(url_for("settings")), 400

        errors = validators.validate_password(new_password, confirm_password)
        if new_password and check_password_hash(user.get("password_hash", ""), new_password):
            errors.append("New password must be different from the current password.")
        if errors:
            for error in errors:
                flash(error, "error")
            return redirect(url_for("settings")), 400

        firebase_service.update_document(
            USERS_COLLECTION,
            user["id"],
            {
                "password_hash": generate_password_hash(new_password),
                "updated_at": firebase_service.server_timestamp(),
            },
        )
        # Keep the mirrored Firebase Authentication password in sync.
        if user.get("auth_uid"):
            firebase_service.auth_update_password(user["auth_uid"], new_password)
        firebase_service.log_activity(user["id"], "auth.password_change", "Password changed")
        flash("Password changed successfully.", "success")
        return redirect(url_for("settings"))

    # -- QR generation (Phase 3) ----------------------------------------
    # Preview generation is intentionally available without an account
    # and in Firebase Setup Mode: it happens entirely in memory and
    # stores nothing. Saving to the cloud requires login (Phase 4).

    @app.get("/generate")
    def generate():
        return render_template("generate.html", qr_types=qr_service.QR_TYPES)

    @app.post("/api/qr/preview")
    def qr_preview():
        return _generate_preview_response()

    # -- Saved QR codes / history (Phase 4) ------------------------------

    @app.post("/api/qr/save")
    @login_required
    def qr_save():
        """Save the submitted QR design to Firestore."""
        if not firebase_service.is_firebase_configured():
            return jsonify({"error": "firebase_not_configured"}), 503
        try:
            document, _png = _save_static_qr(get_current_user())
        except qr_service.QRValidationError as error:
            return jsonify({"error": "validation_error", "message": str(error)}), 400

        firebase_service.log_activity(
            document["user_id"], "qr.create", f"Saved QR '{document.get('title', '')}'"
        )
        return jsonify(
            {
                "id": document["id"],
                "title": document["title"],
                "message": "QR code saved to your cloud history.",
                "history_url": url_for("history"),
                "image_url": url_for("qr_image", qr_id=document["id"]),
            }
        ), 201

    @app.get("/history")
    @app.get("/my-qr-codes")
    @login_required
    def history():
        """My QR Codes: the signed-in user's saved QR codes only."""
        user = get_current_user()
        search = request.args.get("q", "").strip().lower()
        type_filter = request.args.get("type", "all").lower()
        date_filter = request.args.get("date", "all").lower()

        documents = firebase_service.query_documents(
            QR_CODES_COLLECTION,
            filters=[("user_id", "==", user["id"])],
        )
        items = [_prepare_qr_for_display(doc) for doc in documents]
        items.sort(key=lambda item: item["created_sort"], reverse=True)

        if type_filter != "all":
            items = [item for item in items if item.get("qr_type") == type_filter]
        if date_filter in {"today", "7days", "30days"}:
            now = datetime.now(timezone.utc)
            window = {
                "today": timedelta(days=1),
                "7days": timedelta(days=7),
                "30days": timedelta(days=30),
            }[date_filter]
            items = [
                item
                for item in items
                if item["created_sort"] != datetime.min.replace(tzinfo=timezone.utc)
                and now - item["created_sort"] <= window
            ]
        if search:
            items = [
                item
                for item in items
                if search in item.get("title", "").lower()
                or search in item.get("content_summary", "").lower()
                or search in item.get("type_label", "").lower()
            ]

        return render_template(
            "history.html",
            qr_codes=items,
            search=request.args.get("q", ""),
            type_filter=type_filter,
            date_filter=date_filter,
            total_count=len(documents),
        )

    @app.get("/qr/<qr_id>/image")
    @login_required
    def qr_image(qr_id: str):
        """Serve a saved QR PNG only to its owner (never a public URL)."""
        document = get_owned_document(QR_CODES_COLLECTION, qr_id)
        if document is None:
            abort(404)
        png_bytes = firebase_service.download_bytes(document["storage_path"])
        return send_file(io.BytesIO(png_bytes), mimetype="image/png")

    @app.get("/qr/<qr_id>/download")
    @login_required
    def qr_download(qr_id: str):
        """Download a saved QR PNG; same ownership rule as the image."""
        document = get_owned_document(QR_CODES_COLLECTION, qr_id)
        if document is None:
            abort(404)
        png_bytes = firebase_service.download_bytes(document["storage_path"])
        safe_title = re.sub(r"[^A-Za-z0-9_-]+", "-", document.get("title", "qr-code")).strip("-")
        return send_file(
            io.BytesIO(png_bytes),
            mimetype="image/png",
            as_attachment=True,
            download_name=f"{safe_title or 'qr-code'}.png",
        )

    @app.post("/qr/<qr_id>/delete")
    @login_required
    def qr_delete(qr_id: str):
        """Delete a saved QR's stored image and Firestore document."""
        document = get_owned_document(QR_CODES_COLLECTION, qr_id)
        if document is None:
            abort(404)

        # _delete_saved_qr also removes the dynamic link + scan history
        # when this history item happens to be a dynamic QR (Phase 5).
        storage_warning = _delete_saved_qr(document)
        firebase_service.log_activity(
            document["user_id"], "qr.delete", f"Deleted QR '{document.get('title', '')}'"
        )

        if storage_warning:
            flash("QR record deleted, but its image could not be removed from cloud storage.", "warning")
        else:
            flash("QR code deleted.", "success")
        return redirect(url_for("history"))

    # -- Dynamic QR codes (Phase 5) ---------------------------------------
    # The printed QR encodes /r/<code> forever. Only the destination in
    # Firestore changes, which is why the same image keeps working.

    @app.get("/dynamic")
    @login_required
    def dynamic_qr():
        user = get_current_user()
        links = firebase_service.query_documents(
            DYNAMIC_LINKS_COLLECTION,
            filters=[("user_id", "==", user["id"])],
        )
        prepared = []
        for link in links:
            item = dict(link)
            item["short_code"] = item["id"]
            item["redirect_url"] = _redirect_url(item["id"])
            created = _coerce_datetime(item.get("created_at"))
            item["created_display"] = (
                created.strftime("%d %b %Y, %I:%M %p") if created else "Date unavailable"
            )
            prepared.append(item)
        prepared.sort(
            key=lambda item: _coerce_datetime(item.get("created_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )

        return render_template(
            "dynamic_qr.html",
            dynamic_links=prepared,
            base_url_is_local=("127.0.0.1" in Config.BASE_URL or "localhost" in Config.BASE_URL),
            base_url=Config.BASE_URL,
        )

    @app.post("/dynamic/create")
    @login_required
    def dynamic_create():
        if not firebase_service.is_firebase_configured():
            flash("Dynamic QR codes need Firebase. Finish the setup first.", "error")
            return redirect(url_for("dynamic_qr"))
        try:
            link, _qr = _create_dynamic_qr(get_current_user())
        except qr_service.QRValidationError as error:
            flash(str(error), "error")
            return redirect(url_for("dynamic_qr")), 400

        firebase_service.log_activity(
            link["user_id"], "dynamic.create",
            f"Created dynamic QR '{link.get('title', '')}' (/r/{link['id']})",
        )
        flash(
            f"Dynamic QR created. It will always point through {link['redirect_url']}.",
            "success",
        )
        return redirect(url_for("dynamic_qr"))

    @app.post("/dynamic/<short_code>/destination")
    @login_required
    def dynamic_update_destination(short_code: str):
        link = get_owned_document(DYNAMIC_LINKS_COLLECTION, short_code)
        if link is None:
            abort(404)
        try:
            destination = _normalise_destination(request.form.get("destination_url", ""))
        except qr_service.QRValidationError as error:
            flash(str(error), "error")
            return redirect(url_for("dynamic_qr")), 400

        firebase_service.update_document(
            DYNAMIC_LINKS_COLLECTION,
            short_code,
            {
                "destination_url": destination,
                "updated_at": firebase_service.server_timestamp(),
            },
        )
        # Keep the history card's summary in sync with the destination.
        if link.get("qr_id"):
            try:
                firebase_service.update_document(
                    QR_CODES_COLLECTION,
                    link["qr_id"],
                    {
                        "content_summary": f"Dynamic QR → {destination}",
                        "updated_at": firebase_service.server_timestamp(),
                    },
                )
            except Exception:
                pass
        firebase_service.log_activity(
            link["user_id"], "dynamic.update",
            f"Changed destination of '{link.get('title', '')}' (/r/{short_code})",
        )
        flash("Destination updated. The printed QR code has not changed.", "success")
        return redirect(url_for("dynamic_qr"))

    @app.post("/dynamic/<short_code>/toggle")
    @login_required
    def dynamic_toggle(short_code: str):
        link = get_owned_document(DYNAMIC_LINKS_COLLECTION, short_code)
        if link is None:
            abort(404)
        new_state = not bool(link.get("is_active", True))
        firebase_service.update_document(
            DYNAMIC_LINKS_COLLECTION,
            short_code,
            {
                "is_active": new_state,
                "updated_at": firebase_service.server_timestamp(),
            },
        )
        firebase_service.log_activity(
            link["user_id"], "dynamic.toggle",
            f"{'Enabled' if new_state else 'Disabled'} dynamic QR '{link.get('title', '')}' (/r/{short_code})",
        )
        flash(
            "Dynamic QR enabled." if new_state else "Dynamic QR disabled. Scans will see a disabled message.",
            "success",
        )
        return redirect(url_for("dynamic_qr"))

    @app.post("/dynamic/<short_code>/delete")
    @login_required
    def dynamic_delete(short_code: str):
        link = get_owned_document(DYNAMIC_LINKS_COLLECTION, short_code)
        if link is None:
            abort(404)
        qr_document = (
            get_owned_document(QR_CODES_COLLECTION, link["qr_id"])
            if link.get("qr_id")
            else None
        )
        if qr_document is not None:
            _delete_saved_qr(qr_document)
        else:
            # Fallback if the QR record is already missing.
            try:
                firebase_service.delete_subcollection_documents(
                    DYNAMIC_LINKS_COLLECTION, short_code, "scans"
                )
            except Exception:
                pass
            firebase_service.delete_document(DYNAMIC_LINKS_COLLECTION, short_code)
        firebase_service.log_activity(
            link["user_id"], "dynamic.delete",
            f"Deleted dynamic QR '{link.get('title', '')}' (/r/{short_code})",
        )
        flash("Dynamic QR deleted.", "success")
        return redirect(url_for("dynamic_qr"))

    @app.get("/r/<short_code>")
    def dynamic_redirect(short_code: str):
        """Public scan endpoint: redirect to the latest destination.

        Security/behaviour rules:
        - unknown code -> 404, disabled code -> 410 (no redirect)
        - destinations are re-validated as http/https at scan time,
          so a bad stored value can never become an open redirect
        - scan logging (Phase 6) never stores an IP address
        """
        if not firebase_service.is_firebase_configured():
            return (
                "<h1>QR service unavailable</h1>"
                "<p>This QR code cannot be resolved right now.</p>"
            ), 503

        link = firebase_service.get_document(DYNAMIC_LINKS_COLLECTION, short_code)
        if link is None:
            return (
                "<h1>QR code not found</h1>"
                "<p>This QR code does not exist or has been deleted.</p>"
            ), 404
        if not link.get("is_active", True):
            return (
                "<h1>QR code disabled</h1>"
                "<p>The owner has disabled this QR code.</p>"
            ), 410

        destination = link.get("destination_url", "")
        if not validators.is_safe_url(destination):
            return (
                "<h1>Invalid destination</h1>"
                "<p>This QR code has no valid destination.</p>"
            ), 502

        # Record the scan for Phase 6 analytics. A logging failure must
        # never break the redirect itself.
        try:
            firebase_service.add_subcollection_document(
                DYNAMIC_LINKS_COLLECTION,
                short_code,
                "scans",
                {"scanned_at": firebase_service.server_timestamp()},
            )
            firebase_service.increment_field(
                DYNAMIC_LINKS_COLLECTION, short_code, "scan_count", 1
            )
            firebase_service.update_document(
                DYNAMIC_LINKS_COLLECTION,
                short_code,
                {"last_scan_at": firebase_service.server_timestamp()},
            )
        except Exception:
            pass

        response = redirect(destination, code=302)
        # Do not let browsers/proxies cache an old destination.
        response.headers["Cache-Control"] = "no-store"
        return response

    # -- Analytics (Phase 6) ----------------------------------------------

    @app.get("/analytics")
    @login_required
    def analytics():
        """Scan analytics for the signed-in user's dynamic QRs only."""
        user = get_current_user()
        links = firebase_service.query_documents(
            DYNAMIC_LINKS_COLLECTION,
            filters=[("user_id", "==", user["id"])],
        )

        # Per-link scan events (college-project scale: at most 1000
        # recent events per link are loaded for the statistics).
        scans_by_code: dict[str, list[dict]] = {}
        rows = []
        all_scan_times: list[datetime] = []
        for link in links:
            code = link["id"]
            scans = _load_scans(code)
            scans_by_code[code] = scans
            times = [scan["scanned_sort"] for scan in scans if scan["scanned_sort"]]
            all_scan_times.extend(times)

            last_scan = _coerce_datetime(link.get("last_scan_at")) or (times[0] if times else None)
            row = dict(link)
            row["short_code"] = code
            row["total_scans"] = int(link.get("scan_count") or len(scans))
            row["last_scan_display"] = (
                last_scan.strftime("%d %b %Y, %I:%M %p") if last_scan else "Never scanned"
            )
            row["redirect_url"] = _redirect_url(code)
            rows.append(row)

        rows.sort(key=lambda row: row["total_scans"], reverse=True)

        now = datetime.now(timezone.utc)
        overview = {
            "dynamic_total": len(rows),
            "active_total": sum(1 for row in rows if row.get("is_active", True)),
            "disabled_total": sum(1 for row in rows if not row.get("is_active", True)),
            "total_scans": sum(row["total_scans"] for row in rows),
            "scans_today": sum(1 for t in all_scan_times if t.date() == now.date()),
            "scans_7_days": sum(1 for t in all_scan_times if now - t <= timedelta(days=7)),
            "scans_30_days": sum(1 for t in all_scan_times if now - t <= timedelta(days=30)),
        }

        # Detail panel: ?code=<short_code>, defaulting to the most
        # scanned link. A foreign or unknown code is a safe 404.
        selected = None
        detail = None
        requested_code = request.args.get("code", "").strip()
        if requested_code:
            selected = get_owned_document(DYNAMIC_LINKS_COLLECTION, requested_code)
            if selected is None:
                abort(404)
        elif rows:
            selected = firebase_service.get_document(
                DYNAMIC_LINKS_COLLECTION, rows[0]["short_code"]
            )

        if selected is not None:
            code = selected["id"]
            scans = scans_by_code.get(code)
            if scans is None:
                scans = _load_scans(code)
            times = [scan["scanned_sort"] for scan in scans if scan["scanned_sort"]]
            chart = _daily_scan_counts(times, days=30)
            busiest = max(chart, key=lambda day: day["count"]) if chart else None

            selected_row = dict(selected)
            selected_row["short_code"] = code
            selected_row["redirect_url"] = _redirect_url(code)
            detail = {
                "link": selected_row,
                "total_scans": int(selected.get("scan_count") or len(scans)),
                "scans_today": sum(1 for t in times if t.date() == now.date()),
                "scans_7_days": sum(1 for t in times if now - t <= timedelta(days=7)),
                "average_per_day_30": round(
                    sum(1 for t in times if now - t <= timedelta(days=30)) / 30, 2
                ),
                "busiest_day": busiest,
                "chart": chart,
                # History table shows the 50 most recent scans.
                "recent_scans": scans[:50],
            }

        return render_template(
            "analytics.html",
            overview=overview,
            rows=rows,
            detail=detail,
        )

    return app


app = create_app()

if __name__ == "__main__":
    # debug=True is for local development only. Never use it in production.
    app.run(host="127.0.0.1", port=5000, debug=True)
