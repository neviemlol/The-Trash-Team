"""Sign-in, registration and server-side sessions backed by PostgreSQL.

Pages:  GET  /login, /register, /register/resident, /register/collector
API:    POST /api/auth/login, /api/auth/register, /api/auth/logout
        GET  /api/auth/me
Helpers used by other blueprints: current_user(), page_login_required,
api_login_required, require_csrf, same_origin_ok.
"""
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

import psycopg2
import requests
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import Blueprint, current_app, g, jsonify, make_response, redirect, request, send_from_directory
from psycopg2 import errors as pg_errors
from psycopg2.extras import RealDictCursor

from db import get_db_connection

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

SESSION_COOKIE = "binwise_session"
SESSION_LIFETIME = timedelta(hours=int(os.environ.get("SESSION_LIFETIME_HOURS", "12")))
MAX_COLLECTOR_KEY_FAILURES = 3

# Where to forward each successful registration. Override with the
# REGISTRATION_FORWARD_URL environment variable; empty disables forwarding.
REGISTRATION_FORWARD_URL = os.environ.get("REGISTRATION_FORWARD_URL", "http://10.61.1.89:5000/api/register/")
REGISTRATION_FORWARD_TIMEOUT = float(os.environ.get("REGISTRATION_FORWARD_TIMEOUT", "5"))

# (limit, window in seconds). Counters live in PostgreSQL so every server
# process shares them.
RATE_LIMITS = {
    "login_ip":          (30, 15 * 60),
    "login_email":       (10, 15 * 60),
    "register_ip":       (20, 60 * 60),
    # Submitted admin keys, regardless of target email: stops one client
    # from guessing the key by rotating through many email addresses.
    "collector_key_ip":  (10, 60 * 60),
    # Ceiling across all clients, against distributed guessing.
    "collector_key_all": (100, 60 * 60),
}

password_hasher = PasswordHasher()  # Argon2id, library-recommended parameters
# Used to spend the same time on unknown emails as on wrong passwords.
_DUMMY_HASH = password_hasher.hash(secrets.token_urlsafe(16))

bp = Blueprint("auth", __name__)

# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
PASSWORD_MAX = 256
NAME_MAX = 100

# Keep in sync with PASSWORD_RULES in frontend/auth.js.
PASSWORD_RULES = [
    ("length",  "At least 10 characters",                          lambda p: len(p) >= 10),
    ("upper",   "At least one uppercase letter",                   lambda p: any(c.isupper() for c in p)),
    ("digits",  "At least two digits (0–9)",                       lambda p: sum(c in "0123456789" for c in p) >= 2),
    ("special", "At least one special character, such as !, @, or #",
                lambda p: any(not c.isalnum() and not c.isspace() for c in p)),
]


def normalize_email(value):
    return value.strip().lower() if isinstance(value, str) else ""


def password_failures(password):
    """Return the (key, label) pairs of every password rule not satisfied."""
    return [(key, label) for key, label, ok in PASSWORD_RULES if not ok(password)]


def _clean_name(value):
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def validate_registration(data, account_type):
    """Validate a registration request. Returns (clean_fields, field_errors, missing_rules)."""
    errors = {}
    first = _clean_name(data.get("firstName"))
    last = _clean_name(data.get("lastName"))
    email = normalize_email(data.get("email"))
    password = data.get("password") if isinstance(data.get("password"), str) else ""

    for key, value, label in (("firstName", first, "First name"), ("lastName", last, "Last name")):
        if not value:
            errors[key] = label + " is required."
        elif len(value) > NAME_MAX:
            errors[key] = "%s must be at most %d characters." % (label, NAME_MAX)
        elif any(ord(c) < 32 or ord(c) == 127 for c in value):
            errors[key] = label + " contains invalid characters."

    if not email:
        errors["email"] = "Email is required."
    elif len(email) > 254 or not EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."

    missing = []
    if not password:
        errors["password"] = "Password is required."
        missing = [key for key, _label, _ok in PASSWORD_RULES]
    elif len(password) > PASSWORD_MAX:
        errors["password"] = "Password must be at most %d characters." % PASSWORD_MAX
    else:
        failures = password_failures(password)
        if failures:
            missing = [key for key, _ in failures]
            errors["password"] = "Password is missing: " + "; ".join(label for _, label in failures) + "."

    admin_key = None
    if account_type == "collector":
        admin_key = data.get("adminKey")
        if not isinstance(admin_key, str) or not admin_key:
            errors["adminKey"] = "Admin key is required."
            admin_key = None
        elif len(admin_key) > 512:
            errors["adminKey"] = "Admin key is too long."

    clean = {"first": first, "last": last, "email": email, "password": password, "admin_key": admin_key}
    return clean, errors, missing


# --------------------------------------------------------------------------
# Request helpers
# --------------------------------------------------------------------------

def json_error(status, message, **extra):
    body = {"error": message}
    body.update(extra)
    return jsonify(body), status


def client_ip():
    return request.remote_addr or "unknown"


def same_origin_ok():
    """Reject cross-site browser requests (state-changing endpoints)."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in ("http", "https") and parsed.netloc == request.host


def json_body():
    """Parse a JSON object body; None if absent/invalid. Requires JSON content
    type, which a cross-site HTML form cannot send without a CORS preflight."""
    if not request.is_json:
        return None
    if request.content_length is not None and request.content_length > 16384:
        return None
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def rate_limited(connection, bucket, subject):
    """Count one hit in the bucket's current window; True if over the limit.
    The upsert is atomic, so concurrent requests are all counted."""
    limit, window = RATE_LIMITS[bucket]
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO auth_rate_limits (bucket, subject, window_start, hits)
            VALUES (%s, %s, to_timestamp(floor(extract(epoch FROM now()) / %s) * %s), 1)
            ON CONFLICT (bucket, subject, window_start)
            DO UPDATE SET hits = auth_rate_limits.hits + 1
            RETURNING hits
            """,
            (bucket, subject[:255], window, window),
        )
        hits = cursor.fetchone()[0]
    connection.commit()
    return hits > limit


def too_many_requests(bucket):
    response = make_response(*json_error(429, "Too many attempts. Please wait a while and try again."))
    response.headers["Retry-After"] = str(RATE_LIMITS[bucket][1])
    return response


def _token_hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def public_user(user):
    return {
        "firstName": user["first_name"],
        "lastName": user["last_name"],
        "email": user["email"],
        "role": user["role"],
    }


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------

def current_user():
    """The signed-in user for this request (dict incl. csrf_token) or None."""
    if "auth_user" in g:
        return g.auth_user
    g.auth_user = None
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 128:
        return None
    connection = get_db_connection()
    try:
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT u.user_id, u.first_name, u.last_name, u.email, u.role, s.csrf_token
                  FROM user_sessions s
                  JOIN users u ON u.user_id = s.user_id
                 WHERE s.token_hash = %s AND s.expires_at > now()
                """,
                (psycopg2.Binary(_token_hash(token)),),
            )
            g.auth_user = cursor.fetchone()
    finally:
        connection.close()
    return g.auth_user


def _set_session_cookie(response, token):
    secure_env = os.environ.get("SESSION_COOKIE_SECURE", "auto").lower()
    secure = request.is_secure if secure_env == "auto" else secure_env in ("1", "true", "yes")
    response.set_cookie(
        SESSION_COOKIE, token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True, secure=secure, samesite="Lax", path="/",
    )


def _clear_session_cookie(response):
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="Lax")


def page_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            response = redirect("/login")
            if request.cookies.get(SESSION_COOKIE):
                _clear_session_cookie(response)
            return response
        return view(*args, **kwargs)
    return wrapped


def api_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return json_error(401, "Your session has ended. Please sign in again.", signedOut=True)
        return view(*args, **kwargs)
    return wrapped


def require_csrf():
    """For session-authenticated state changes: same origin + per-session token."""
    user = current_user()
    supplied = request.headers.get("X-Binwise-Token", "")
    if (not same_origin_ok() or user is None
            or not hmac.compare_digest(supplied.encode(), user["csrf_token"].encode())):
        return json_error(403, "Invalid session token. Refresh the page.")
    return None


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------

def send_page(name):
    response = send_from_directory(FRONTEND_DIR, name)
    response.headers["Cache-Control"] = "no-store"
    return response


def _signed_out_page(name):
    if current_user() is not None:
        return redirect("/")
    return send_page(name)


@bp.get("/login")
def login_page():
    return _signed_out_page("login.html")


@bp.get("/register")
def register_choice_page():
    return _signed_out_page("register.html")


@bp.get("/register/resident")
@bp.get("/register/collector")
def register_form_page():
    return _signed_out_page("register-form.html")


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------

@bp.post("/api/auth/login")
def login():
    if not same_origin_ok():
        return json_error(403, "Cross-site request rejected.")
    data = json_body()
    if data is None:
        return json_error(400, "Invalid request.")
    email = normalize_email(data.get("email"))
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    if not email or not password:
        return json_error(400, "Enter your email and password.")

    connection = get_db_connection()
    try:
        if rate_limited(connection, "login_ip", client_ip()):
            return too_many_requests("login_ip")
        if rate_limited(connection, "login_email", email):
            return too_many_requests("login_email")

        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                "SELECT user_id, first_name, last_name, email, role, password_hash"
                "  FROM users WHERE lower(email) = %s",
                (email,),
            )
            user = cursor.fetchone()

        valid = False
        if len(password) <= PASSWORD_MAX:
            try:
                valid = password_hasher.verify(user["password_hash"] if user else _DUMMY_HASH, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
        if not user or not valid:
            return json_error(401, "Incorrect email or password.")

        token = secrets.token_urlsafe(32)
        with connection.cursor() as cursor:
            if password_hasher.check_needs_rehash(user["password_hash"]):
                cursor.execute(
                    "UPDATE users SET password_hash = %s WHERE user_id = %s",
                    (password_hasher.hash(password), user["user_id"]),
                )
            cursor.execute("DELETE FROM user_sessions WHERE expires_at <= now()")
            cursor.execute("DELETE FROM auth_rate_limits WHERE window_start < now() - interval '1 day'")
            cursor.execute(
                "INSERT INTO user_sessions (token_hash, user_id, csrf_token, expires_at)"
                " VALUES (%s, %s, %s, now() + %s)",
                (psycopg2.Binary(_token_hash(token)), user["user_id"],
                 secrets.token_urlsafe(32), SESSION_LIFETIME),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        current_app.logger.exception("Sign-in failed")
        return json_error(500, "Sign-in is unavailable right now. Try again shortly.")
    finally:
        connection.close()

    response = make_response(jsonify({"success": True, "user": public_user(user), "redirect": "/"}))
    _set_session_cookie(response, token)
    return response


@bp.post("/api/auth/logout")
def logout():
    token = request.cookies.get(SESSION_COOKIE)
    if current_user() is not None:
        failure = require_csrf()
        if failure:
            return failure
    if token and len(token) <= 128:
        connection = get_db_connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM user_sessions WHERE token_hash = %s",
                               (psycopg2.Binary(_token_hash(token)),))
            connection.commit()
        finally:
            connection.close()
    response = make_response(jsonify({"success": True, "redirect": "/login"}))
    _clear_session_cookie(response)
    return response


@bp.get("/api/auth/me")
@api_login_required
def me():
    return jsonify({"user": public_user(current_user())})


@bp.post("/api/auth/register")
def register():
    if not same_origin_ok():
        return json_error(403, "Cross-site request rejected.")
    data = json_body()
    if data is None:
        return json_error(400, "Invalid request.")
    account_type = data.get("accountType")
    if account_type not in ("resident", "collector"):
        return json_error(400, "Choose a resident or collector account.")

    clean, field_errors, missing_rules = validate_registration(data, account_type)

    connection = get_db_connection()
    try:
        if rate_limited(connection, "register_ip", client_ip()):
            return too_many_requests("register_ip")

        # Invalid details never reach the admin-key check, so they never
        # count as a key attempt.
        if field_errors:
            return json_error(400, "Please correct the highlighted fields.",
                              fieldErrors=field_errors, passwordMissing=missing_rules)

        password_hash = password_hasher.hash(clean["password"])

        if account_type == "resident":
            return _insert_user(connection, clean, password_hash, "resident")
        return _register_collector(connection, clean, password_hash)
    except Exception:
        connection.rollback()
        current_app.logger.exception("Registration failed")
        return json_error(500, "Registration is unavailable right now. Try again shortly.")
    finally:
        connection.close()


def collector_signature(admin_key, email, role, password_hash):
    """HMAC-SHA256 over a forwarded account, keyed with COLLECTOR_ADMIN_KEY."""
    message = "\n".join((email, role, password_hash)).encode("utf-8")
    return hmac.new(admin_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _forward_registration(clean, role, password_hash):
    """POST the registration details to the external collection server.

    Best-effort: any failure is logged and swallowed so it never breaks a
    sign-up. Sends the Argon2 password hash (the same value stored in the
    database), never the plaintext password.
    """
    if not REGISTRATION_FORWARD_URL:
        return
    payload = {
        "firstName": clean["first"],
        "lastName": clean["last"],
        "email": clean["email"],
        "password": password_hash,
        "role": role,
    }
    # The receiving /api/register/ requires the shared ingestion key. For a
    # collector it also requires proof that the admin key was checked here:
    # an HMAC of this exact account made with COLLECTOR_ADMIN_KEY (the key
    # itself is never sent).
    headers = {"Authorization": "Bearer " + os.environ.get("BINWISE_INGEST_TOKEN", "")}
    if role == "collector":
        headers["X-Collector-Signature"] = collector_signature(
            os.environ.get("COLLECTOR_ADMIN_KEY", ""), clean["email"], role, password_hash)
    try:
        response = requests.post(REGISTRATION_FORWARD_URL, json=payload, headers=headers,
                                 timeout=REGISTRATION_FORWARD_TIMEOUT)
        if response.status_code >= 400:
            current_app.logger.warning("Forwarding registration to %s was refused (HTTP %s)",
                                       REGISTRATION_FORWARD_URL, response.status_code)
    except Exception:
        current_app.logger.exception("Forwarding registration to %s failed",
                                     REGISTRATION_FORWARD_URL)


def _insert_user(connection, clean, password_hash, role):
    """Insert the user in the open transaction and commit; 409 on duplicate email."""
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO users (name, first_name, last_name, email, password_hash, role)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                ((clean["first"] + " " + clean["last"])[:100], clean["first"], clean["last"],
                 clean["email"], password_hash, role),
            )
        connection.commit()
    except pg_errors.UniqueViolation:
        connection.rollback()
        return json_error(409, "An account with this email already exists.",
                          fieldErrors={"email": "An account with this email already exists."})
    _forward_registration(clean, role, password_hash)
    return jsonify({"success": True, "redirect": "/login?registered=1"}), 201


def _locked_response():
    message = "Collector registration is locked for this email address after 3 incorrect admin key attempts."
    return json_error(423, message, locked=True, attemptsRemaining=0, fieldErrors={"adminKey": message})


def _register_collector(connection, clean, password_hash):
    server_key = os.environ.get("COLLECTOR_ADMIN_KEY", "")
    if not server_key:
        current_app.logger.error("COLLECTOR_ADMIN_KEY is not set; collector registration disabled")
        return json_error(503, "Collector registration is not available right now.")

    email = clean["email"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT locked_at FROM collector_key_attempts WHERE email = %s", (email,))
        row = cursor.fetchone()
    connection.commit()
    if row is not None and row[0] is not None:
        return _locked_response()

    # A submitted key is about to be checked: apply the cross-email limits.
    if rate_limited(connection, "collector_key_ip", client_ip()):
        return too_many_requests("collector_key_ip")
    if rate_limited(connection, "collector_key_all", "*"):
        return too_many_requests("collector_key_all")

    with connection.cursor() as cursor:
        # Make sure the row exists, then lock it. Concurrent requests for the
        # same email wait here, so every failure is counted exactly once and
        # nothing gets past a lock set by a request that finished first.
        cursor.execute(
            "INSERT INTO collector_key_attempts (email) VALUES (%s) ON CONFLICT (email) DO NOTHING",
            (email,),
        )
        cursor.execute(
            "SELECT failed_attempts, locked_at FROM collector_key_attempts WHERE email = %s FOR UPDATE",
            (email,),
        )
        failed, locked_at = cursor.fetchone()
        if locked_at is not None:
            connection.commit()
            return _locked_response()

        key_ok = hmac.compare_digest(
            hashlib.sha256(clean["admin_key"].encode("utf-8")).digest(),
            hashlib.sha256(server_key.encode("utf-8")).digest(),
        )
        if not key_ok:
            cursor.execute(
                """
                UPDATE collector_key_attempts
                   SET failed_attempts = failed_attempts + 1,
                       last_failed_at = now(),
                       locked_at = CASE WHEN failed_attempts + 1 >= %s THEN now() END
                 WHERE email = %s
             RETURNING failed_attempts
                """,
                (MAX_COLLECTOR_KEY_FAILURES, email),
            )
            failed = cursor.fetchone()[0]
            connection.commit()
            remaining = MAX_COLLECTOR_KEY_FAILURES - failed
            if remaining <= 0:
                return _locked_response()
            message = "Incorrect admin key. %d attempt%s remaining." % (remaining, "" if remaining == 1 else "s")
            return json_error(403, message, attemptsRemaining=remaining,
                              fieldErrors={"adminKey": message})

    # Correct key: create the collector while still holding the row lock.
    return _insert_user(connection, clean, password_hash, "collector")
